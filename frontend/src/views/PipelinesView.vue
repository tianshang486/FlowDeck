<script setup lang="ts">
/* ============================================================
   PipelinesView：流水线列表（数据密集表格）
   - 搜索（id/name 前端过滤）+ 状态 chips（全部/运行中/已暂停）
   - 列：选择 / 流水线 / 描述 / 状态 / 最近运行 / 下次执行 / 触发器摘要 / 操作
   - 立即运行：无参数直接跑 → Toast + 跳运行详情；有参数跳详情页
   - 暂停：弹对话框选「一直暂停」或「暂停至指定时间自动恢复」；
     行内显示「暂停至 xx」徽标；批量勾选后工具条支持批量暂停/恢复
   ============================================================ */
import { computed, onMounted, ref } from 'vue'
import { useRouter } from 'vue-router'
import { useI18n } from 'vue-i18n'
import {
  getPipelines,
  runPipeline,
  pausePipeline,
  resumePipeline,
  batchPausePipelines,
  batchResumePipelines,
} from '../api/client'
import type { PipelineListItem } from '../api/types'
import { useAppStore } from '../stores/app'
import { useToast } from '../components/Toast'
import { formatDateTime, formatDuration, formatRelative } from '../composables/format'
import PageHeader from '../components/PageHeader.vue'
import Card from '../components/Card.vue'
import Empty from '../components/Empty.vue'
import StatusBadge from '../components/StatusBadge.vue'
import Btn from '../components/Btn.vue'
import Spinner from '../components/Spinner.vue'
import Modal from '../components/Modal.vue'
import DatePickerField from '../components/DatePickerField.vue'

const router = useRouter()
const appStore = useAppStore()
const toast = useToast()
const { t } = useI18n()

/* ---------------- 数据 ---------------- */

const pipelines = ref<PipelineListItem[]>([])
const loading = ref(true)
const loadError = ref<string | null>(null)

async function load(): Promise<void> {
  loading.value = true
  loadError.value = null
  appStore.begin()
  try {
    const data = await getPipelines()
    pipelines.value = data.pipelines
    // 清掉已不存在的选择项
    const ids = new Set(data.pipelines.map((p) => p.id))
    selected.value = new Set([...selected.value].filter((id) => ids.has(id)))
  } catch (error) {
    loadError.value = (error as Error).message || t('pipelines.loadFailed')
  } finally {
    loading.value = false
    appStore.end()
  }
}

onMounted(load)

/* ---------------- 过滤 ---------------- */

type FilterKind = 'all' | 'running' | 'paused'
const filter = ref<FilterKind>('all')
const query = ref('')

const runningCount = computed(
  () => pipelines.value.filter((p) => p.last_run?.status === 'running' || p.last_run?.status === 'pending').length,
)
const pausedCount = computed(() => pipelines.value.filter((p) => p.paused).length)

const filtered = computed<PipelineListItem[]>(() => {
  let list = pipelines.value
  if (filter.value === 'running') {
    list = list.filter((p) => p.last_run?.status === 'running' || p.last_run?.status === 'pending')
  } else if (filter.value === 'paused') {
    list = list.filter((p) => p.paused)
  }
  const keyword = query.value.trim().toLowerCase()
  if (keyword) {
    list = list.filter(
      (p) => p.id.toLowerCase().includes(keyword) || p.name.toLowerCase().includes(keyword),
    )
  }
  return list
})

const FILTERS = computed<{ value: FilterKind; label: string }[]>(() => [
  { value: 'all', label: t('common.all') },
  { value: 'running', label: t('pipelines.filterRunning') },
  { value: 'paused', label: t('pipelines.filterPaused') },
])

/* ---------------- 批量选择 ---------------- */

const selected = ref<Set<string>>(new Set())

const selectedIds = computed(() => [...selected.value])

const allSelected = computed(
  () => filtered.value.length > 0 && filtered.value.every((p) => selected.value.has(p.id)),
)

function toggleAll(): void {
  if (allSelected.value) {
    selected.value = new Set()
  } else {
    selected.value = new Set(filtered.value.map((p) => p.id))
  }
}

function toggleSelect(id: string): void {
  const next = new Set(selected.value)
  if (next.has(id)) {
    next.delete(id)
  } else {
    next.add(id)
  }
  selected.value = next
}

function clearSelection(): void {
  selected.value = new Set()
}

/* ---------------- 暂停对话框（单条 / 批量共用） ---------------- */

const pauseDialog = ref<{
  open: boolean
  ids: string[]
  mode: 'forever' | 'until'
  resumeAt: string
}>({ open: false, ids: [], mode: 'forever', resumeAt: '' })

const pauseBusy = ref(false)
const pauseAffected = computed(() => pauseDialog.value.ids.length)

/** 默认恢复时间：当前时间 +1 小时（服务器/浏览器本地墙钟，空格分隔由 DatePickerField 提交） */
function defaultResumeAt(): string {
  const target = new Date(Date.now() + 60 * 60 * 1000)
  const pad = (n: number) => String(n).padStart(2, '0')
  return `${target.getFullYear()}-${pad(target.getMonth() + 1)}-${pad(target.getDate())} ${pad(target.getHours())}:${pad(target.getMinutes())}`
}

/** 恢复日期只能选今天及以后（面板粒度到「日」，当天内的过去时间由后端校验兜底） */
function isDateDisabled(ts: number): boolean {
  const d = new Date(ts)
  const today = new Date()
  return new Date(d.getFullYear(), d.getMonth(), d.getDate()).getTime()
    < new Date(today.getFullYear(), today.getMonth(), today.getDate()).getTime()
}

function openPauseDialog(ids: string[]): void {
  if (!ids.length) {
    toast.warning(t('pipelines.batchNoneSelected'))
    return
  }
  pauseDialog.value = { open: true, ids, mode: 'forever', resumeAt: defaultResumeAt() }
}

async function confirmPause(): Promise<void> {
  const { ids, mode, resumeAt } = pauseDialog.value
  if (mode === 'until' && !resumeAt) return

  pauseBusy.value = true
  appStore.begin()
  try {
    const resumeAtValue = mode === 'until' ? resumeAt : undefined
    if (ids.length === 1) {
      const result = await pausePipeline(ids[0], resumeAtValue)
      const untilText = result.resume_at ? formatDateTime(result.resume_at) : ''
      toast.warning(
        untilText
          ? t('pipelines.pausedUntilToast', { name: displayName(ids[0]), time: untilText })
          : t('pipelines.pausedForever', { name: displayName(ids[0]) }),
      )
    } else {
      await batchPausePipelines(ids, resumeAtValue)
      toast.warning(t('pipelines.batchPauseSuccess', { n: ids.length }))
      clearSelection()
    }
    pauseDialog.value.open = false
    await load()
  } catch (error) {
    toast.error((error as Error).message || t('common.operationFailed'))
  } finally {
    pauseBusy.value = false
    appStore.end()
  }
}

function displayName(id: string): string {
  return pipelines.value.find((p) => p.id === id)?.name ?? id
}

/* ---------------- 行操作 ---------------- */

const busy = ref<{ id: string; op: 'run' | 'pause' } | null>(null)

function isBusy(id: string, op: 'run' | 'pause'): boolean {
  return busy.value?.id === id && busy.value.op === op
}

function openDetail(pipeline: PipelineListItem): void {
  void router.push(`/pipelines/${pipeline.id}`)
}

async function runNow(pipeline: PipelineListItem, event: Event): Promise<void> {
  event.stopPropagation()
  if (pipeline.has_params) {
    // 有参数 → 详情页填参数运行
    void router.push(`/pipelines/${pipeline.id}`)
    return
  }
  busy.value = { id: pipeline.id, op: 'run' }
  try {
    const result = await runPipeline(pipeline.id, null)
    toast.success(t('pipelines.runTriggered', { name: pipeline.name, id: result.run_id }))
    void router.push(`/runs/${result.run_id}`)
  } catch (error) {
    toast.error((error as Error).message || t('pipelines.runTriggerFailed'))
  } finally {
    busy.value = null
  }
}

async function resumeOne(pipeline: PipelineListItem, event: Event): Promise<void> {
  event.stopPropagation()
  busy.value = { id: pipeline.id, op: 'pause' }
  try {
    await resumePipeline(pipeline.id)
    toast.success(t('pipelines.resumed', { name: pipeline.name }))
    await load()
  } catch (error) {
    toast.error((error as Error).message || t('common.operationFailed'))
  } finally {
    busy.value = null
  }
}

function onPauseClick(pipeline: PipelineListItem, event: Event): void {
  event.stopPropagation()
  openPauseDialog([pipeline.id])
}

async function batchResume(): Promise<void> {
  if (!selectedIds.value.length) {
    toast.warning(t('pipelines.batchNoneSelected'))
    return
  }
  appStore.begin()
  try {
    await batchResumePipelines(selectedIds.value)
    toast.success(t('pipelines.batchResumeSuccess', { n: selectedIds.value.length }))
    clearSelection()
    await load()
  } catch (error) {
    toast.error((error as Error).message || t('common.operationFailed'))
  } finally {
    appStore.end()
  }
}

function onRowClick(pipeline: PipelineListItem): void {
  openDetail(pipeline)
}
</script>

<template>
  <div>
    <PageHeader :title="t('pipelines.title')" :subtitle="t('pipelines.subtitle')">
      <template #actions>
        <span class="count-badge">
          {{ t('common.countBadge', { n: pipelines.length }) }}
        </span>
        <Btn size="sm" :loading="loading" @click="load">
          <span v-if="!loading">{{ t('common.refresh') }}</span>
        </Btn>
      </template>
    </PageHeader>

    <!-- 工具条：搜索 + 状态过滤 chips -->
    <div class="toolbar">
      <div class="search">
        <svg class="search__icon" viewBox="0 0 16 16" fill="none" aria-hidden="true">
          <circle cx="7" cy="7" r="4.5" stroke="currentColor" stroke-width="1.5" />
          <path d="M10.5 10.5 L14 14" stroke="currentColor" stroke-width="1.5" stroke-linecap="round" />
        </svg>
        <input
          v-model="query"
          class="fd-input fd-input--surface search__input"
          type="text"
          :placeholder="t('common.searchPlaceholder')"
          spellcheck="false"
        />
        <span
          v-if="query"
          class="search__clear"
          role="button"
          :aria-label="t('common.clearSearch')"
          @click="query = ''"
        >×</span>
      </div>

      <div class="chips">
        <button
          v-for="item in FILTERS"
          :key="item.value"
          class="chip"
          :class="{ 'chip--active': filter === item.value }"
          @click="filter = item.value"
        >
          {{ item.label }}
          <span class="chip__count">
            {{ item.value === 'all' ? pipelines.length : item.value === 'running' ? runningCount : pausedCount }}
          </span>
        </button>
      </div>
    </div>

    <!-- 批量操作条（有勾选时出现） -->
    <Transition name="batch-bar">
      <div v-if="selectedIds.length" class="batch-bar">
        <span class="batch-bar__count">{{ t('common.selectedCount', { n: selectedIds.length }) }}</span>
        <div class="batch-bar__actions">
          <Btn size="sm" variant="primary" @click="batchResume">
            {{ t('pipelines.batchResume') }}
          </Btn>
          <Btn size="sm" @click="openPauseDialog(selectedIds)">
            {{ t('pipelines.batchPause') }}
          </Btn>
          <Btn size="sm" variant="ghost" @click="clearSelection">
            {{ t('pipelines.clearSelection') }}
          </Btn>
        </div>
      </div>
    </Transition>

    <!-- 列表表格 -->
    <Card :padded="false">
      <!-- 加载骨架 -->
      <div v-if="loading && !pipelines.length" class="skeleton">
        <div v-for="i in 5" :key="i" class="skeleton__row" :style="{ '--fd-i': i - 1 }">
          <span class="skeleton__bar skeleton__bar--name" />
          <span class="skeleton__bar skeleton__bar--desc" />
          <span class="skeleton__bar skeleton__bar--short" />
          <span class="skeleton__bar skeleton__bar--short" />
          <span class="skeleton__bar skeleton__bar--mid" />
          <span class="skeleton__bar skeleton__bar--actions" />
        </div>
      </div>

      <div v-else-if="loading" class="table-loading"><Spinner :size="14" /> {{ t('common.refreshing') }}</div>

      <p v-else-if="loadError" class="table-error">
        {{ loadError }}
        <Btn size="sm" @click="load">{{ t('common.retry') }}</Btn>
      </p>

      <Empty
        v-else-if="!pipelines.length"
        :title="t('pipelines.emptyTitle')"
        :description="t('pipelines.emptyDesc')"
      />

      <Empty
        v-else-if="!filtered.length"
        :title="t('pipelines.emptyFilteredTitle')"
        :description="t('pipelines.emptyFilteredDesc')"
      />

      <table v-else class="pl-table">
        <colgroup>
          <col class="col-check" />
          <col class="col-pipeline" />
          <col class="col-desc" />
          <col class="col-status" />
          <col class="col-last" />
          <col class="col-next" />
          <col class="col-triggers" />
          <col class="col-actions" />
        </colgroup>
        <thead>
          <tr>
            <th>
              <input
                type="checkbox"
                class="row-check"
                :checked="allSelected"
                :aria-label="t('pipelines.selectAll')"
                @click.stop
                @change="toggleAll"
              />
            </th>
            <th>{{ t('pipelines.colPipeline') }}</th>
            <th>{{ t('pipelines.colDesc') }}</th>
            <th>{{ t('pipelines.colStatus') }}</th>
            <th>{{ t('pipelines.colLast') }}</th>
            <th>{{ t('pipelines.colNext') }}</th>
            <th>{{ t('pipelines.colTriggers') }}</th>
            <th>{{ t('pipelines.colActions') }}</th>
          </tr>
        </thead>
        <tbody>
          <tr
            v-for="pipeline in filtered"
            :key="pipeline.id"
            class="pl-table__row"
            :class="{ 'pl-table__row--selected': selected.has(pipeline.id) }"
            @click="onRowClick(pipeline)"
          >
            <td>
              <input
                type="checkbox"
                class="row-check"
                :checked="selected.has(pipeline.id)"
                :aria-label="pipeline.name"
                @click.stop
                @change="toggleSelect(pipeline.id)"
              />
            </td>
            <td>
              <div class="cell-pipeline">
                <span class="cell-pipeline__name">{{ pipeline.name }}</span>
                <code class="cell-pipeline__id">{{ pipeline.id }}</code>
              </div>
            </td>
            <td>
              <span class="cell-desc" :title="pipeline.description">{{ pipeline.description }}</span>
            </td>
            <td>
              <div class="cell-status">
                <StatusBadge v-if="pipeline.last_run" :status="pipeline.last_run.status" />
                <span v-else class="cell-status__never">{{ t('common.never') }}</span>
                <span v-if="pipeline.paused" class="fd-tag fd-tag--warning badge-paused" :class="{ 'badge-paused--until': pipeline.resume_at }">
                  <template v-if="pipeline.resume_at">
                    {{ t('common.pausedUntil', { time: formatDateTime(pipeline.resume_at) }) }}
                  </template>
                  <template v-else>{{ t('common.paused') }}</template>
                </span>
              </div>
            </td>
            <td>
              <div v-if="pipeline.last_run" class="cell-last">
                <span
                  class="cell-last__time"
                  :title="formatDateTime(pipeline.last_run.start_time)"
                >
                  {{ formatRelative(pipeline.last_run.start_time) }}
                </span>
                <span class="cell-last__duration">
                  {{ formatDuration(pipeline.last_run.duration) }}
                </span>
              </div>
              <span v-else class="cell-status__never">—</span>
            </td>
            <td>
              <span
                v-if="pipeline.next_run_time"
                class="cell-next"
                :title="formatDateTime(pipeline.next_run_time)"
              >
                {{ formatRelative(pipeline.next_run_time) }}
              </span>
              <span v-else-if="pipeline.paused" class="cell-status__never">{{ t('common.paused') }}</span>
              <span v-else class="cell-status__never">—</span>
            </td>
            <td>
              <div class="cell-triggers">
                <template v-if="pipeline.triggers.length">
                  <span
                    v-for="trigger in pipeline.triggers"
                    :key="trigger.id"
                    class="trigger-chip"
                    :class="{
                      'trigger-chip--disabled': trigger.disabled || trigger.paused,
                    }"
                    :title="`${trigger.id} · ${trigger.schedule_desc}${trigger.disabled ? t('pipelines.triggerDisabled') : trigger.paused ? t('pipelines.triggerCodePaused') : ''}`"
                  >
                    {{ trigger.name }}
                  </span>
                </template>
                <span v-else class="trigger-chip trigger-chip--manual">{{ t('common.manual') }}</span>
              </div>
            </td>
            <td>
              <div class="cell-actions">
                <Btn
                  size="sm"
                  variant="primary"
                  :loading="isBusy(pipeline.id, 'run')"
                  :title="pipeline.has_params ? t('pipelines.runWithParamsHint') : t('pipelines.runNowHint')"
                  @click="runNow(pipeline, $event)"
                >
                  {{ t('common.runNow') }}
                </Btn>
                <Btn
                  v-if="pipeline.paused"
                  size="sm"
                  variant="primary"
                  :loading="isBusy(pipeline.id, 'pause')"
                  @click="resumeOne(pipeline, $event)"
                >
                  {{ t('common.resume') }}
                </Btn>
                <Btn
                  v-else
                  size="sm"
                  :loading="isBusy(pipeline.id, 'pause')"
                  @click="onPauseClick(pipeline, $event)"
                >
                  {{ t('common.pause') }}
                </Btn>
              </div>
            </td>
          </tr>
        </tbody>
      </table>
    </Card>

    <!-- 暂停对话框：一直暂停 / 暂停至指定时间自动恢复 -->
    <Modal :open="pauseDialog.open" :title="t('pipelines.pauseDialogTitle')" width="460px" @close="pauseDialog.open = false">
      <div class="pause-dialog">
        <p class="pause-dialog__affected">{{ t('pipelines.pauseAffected', { n: pauseAffected }) }}</p>

        <label class="pause-option" :class="{ 'pause-option--active': pauseDialog.mode === 'forever' }">
          <input v-model="pauseDialog.mode" type="radio" value="forever" name="pause-mode" />
          <span class="pause-option__body">
            <span class="pause-option__title">{{ t('pipelines.pauseModeForever') }}</span>
            <span class="pause-option__desc">{{ t('pipelines.pauseModeForeverDesc') }}</span>
          </span>
        </label>

        <label class="pause-option" :class="{ 'pause-option--active': pauseDialog.mode === 'until' }">
          <input v-model="pauseDialog.mode" type="radio" value="until" name="pause-mode" />
          <span class="pause-option__body">
            <span class="pause-option__title">{{ t('pipelines.pauseModeUntil') }}</span>
            <span class="pause-option__desc">{{ t('pipelines.pauseModeUntilDesc') }}</span>
          </span>
        </label>

        <div v-if="pauseDialog.mode === 'until'" class="pause-dialog__time">
          <span class="pause-dialog__time-label">
            {{ t('pipelines.pauseResumeAtLabel') }}
          </span>
          <DatePickerField
            v-model="pauseDialog.resumeAt"
            type="datetime"
            :is-date-disabled="isDateDisabled"
            class="pause-dialog__input"
          />
        </div>
      </div>

      <template #footer>
        <Btn variant="ghost" @click="pauseDialog.open = false">{{ t('common.cancel') }}</Btn>
        <Btn
          variant="primary"
          :loading="pauseBusy"
          :disabled="pauseDialog.mode === 'until' && !pauseDialog.resumeAt"
          @click="confirmPause"
        >
          {{ t('pipelines.pauseConfirm') }}
        </Btn>
      </template>
    </Modal>
  </div>
</template>

<style scoped>
/* ---------------- 总数徽标 ---------------- */
.count-badge {
  display: inline-flex;
  align-items: center;
  gap: 3px;
  padding: 4px 12px;
  border: 1px solid var(--accent-line);
  border-radius: var(--radius-pill);
  background: var(--accent-soft);
  color: var(--accent);
  font-size: 12.5px;
  letter-spacing: 0.04em;
}

/* ---------------- 工具条 ---------------- */
.toolbar {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 14px;
  flex-wrap: wrap;
  margin-bottom: 14px;
}

.search {
  position: relative;
  min-width: 240px;
  max-width: 320px;
  flex: 1;
}

.search__icon {
  position: absolute;
  left: 11px;
  top: 50%;
  transform: translateY(-50%);
  width: 14px;
  height: 14px;
  color: var(--text-faint);
  pointer-events: none;
}

/* 边框/背景/focus 三件套在 .fd-input（styles/shared.css），此处只留结构 */
.search__input {
  width: 100%;
  padding: 7px 30px 7px 32px; /* 左侧留搜索图标、右侧留清除按钮位 */
  border-radius: var(--radius-md);
}

.search__input::placeholder {
  color: var(--text-faint);
}

.search__clear {
  position: absolute;
  right: 8px;
  top: 50%;
  transform: translateY(-50%);
  width: 18px;
  height: 18px;
  display: flex;
  align-items: center;
  justify-content: center;
  border-radius: 50%;
  color: var(--text-faint);
  font-size: 14px;
  cursor: pointer;
  transition: var(--transition-fast);
}

.search__clear:hover {
  color: var(--text);
  background: var(--surface-2);
}

/* chips */
.chips {
  display: flex;
  gap: 8px;
  flex-wrap: wrap;
}

.chip {
  display: inline-flex;
  align-items: center;
  gap: 7px;
  padding: 5px 13px;
  border: 1px solid var(--border-strong);
  border-radius: var(--radius-pill);
  background: var(--surface);
  color: var(--text-muted);
  font-size: 12.5px;
  cursor: pointer;
  transition: var(--transition-fast);
}

.chip:hover {
  color: var(--text);
  border-color: var(--accent-line);
}

.chip--active {
  color: var(--accent);
  border-color: var(--accent-line);
  background: var(--accent-soft);
  box-shadow: var(--shadow-glow);
}

.chip__count {
  font-family: var(--font-mono);
  font-size: 11px;
  font-variant-numeric: tabular-nums;
  opacity: 0.75;
}

/* ---------------- 批量操作条 ---------------- */
.batch-bar {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 14px;
  flex-wrap: wrap;
  padding: 9px 16px;
  margin-bottom: 12px;
  border: 1px solid var(--accent-line);
  border-radius: var(--radius-md);
  background: var(--accent-soft);
}

.batch-bar__count {
  font-size: 13px;
  font-weight: 600;
  color: var(--accent);
}

.batch-bar__actions {
  display: flex;
  gap: 8px;
  flex-wrap: wrap;
}

.batch-bar-enter-active,
.batch-bar-leave-active {
  transition:
    opacity 160ms var(--ease-out),
    transform 200ms var(--ease-out);
}

.batch-bar-enter-from,
.batch-bar-leave-to {
  opacity: 0;
  transform: translateY(-4px);
}

/* ---------------- 表格 ---------------- */
.pl-table {
  width: 100%;
  table-layout: fixed;
  font-size: 13px;
}

.pl-table th {
  padding: 12px 14px;
}

.pl-table td {
  padding: 11px 14px;
}

.col-check {
  width: 40px;
}

.col-pipeline {
  width: 168px;
}

/* 描述列（col-desc）不定宽，吸收剩余宽度；窄窗口时收缩、省略号截断 */

.col-status {
  width: 136px;
}

.col-last {
  width: 244px;
}

.col-next {
  width: 92px;
}

.col-triggers {
  width: 240px;
}

.col-actions {
  width: 168px;
}

.pl-table__row {
  cursor: pointer;
}

.pl-table__row--selected {
  background: var(--accent-soft);
}

/* 复选框 */
.row-check {
  width: 15px;
  height: 15px;
  accent-color: var(--accent);
  cursor: pointer;
}

/* 流水线单元格 */
.cell-pipeline {
  display: flex;
  flex-direction: column;
  gap: 1px;
  min-width: 0;
}

.cell-pipeline__name {
  font-family: var(--font-display);
  font-size: 13.5px;
  font-weight: 600;
  color: var(--text-strong);
  white-space: nowrap;
  overflow: hidden;
  text-overflow: ellipsis;
}

.pl-table__row:hover .cell-pipeline__name {
  color: var(--accent);
}

.cell-pipeline__id {
  font-size: 11px;
  color: var(--text-faint);
  white-space: nowrap;
  overflow: hidden;
  text-overflow: ellipsis;
}

/* 描述 */
.cell-desc {
  display: block;
  color: var(--text-muted);
  font-size: 12.5px;
  white-space: nowrap;
  overflow: hidden;
  text-overflow: ellipsis;
}

/* 状态 */
.cell-status {
  display: flex;
  align-items: center;
  gap: 6px;
  flex-wrap: wrap;
}

.cell-status__never {
  color: var(--text-faint);
  font-size: 12px;
}

/* 尺寸/边框微调：底子在 .fd-tag--warning（styles/shared.css） */
.badge-paused {
  padding: 1px 8px;
  font-size: 11px;
  border-color: var(--accent-line);
}

.badge-paused--until {
  font-family: var(--font-mono);
  font-variant-numeric: tabular-nums;
}

/* 最近运行 */
.cell-last {
  display: flex;
  flex-direction: column;
  gap: 1px;
}

.cell-last__time {
  font-size: 12px;
  color: var(--text);
  white-space: nowrap;
}

.cell-last__duration {
  font-family: var(--font-mono);
  font-size: 11.5px;
  color: var(--text-faint);
  font-variant-numeric: tabular-nums;
}

/* 下次执行 */
.cell-next {
  font-size: 12px;
  color: var(--accent);
  white-space: nowrap;
}

/* 触发器 chips */
.cell-triggers {
  display: flex;
  gap: 5px;
  flex-wrap: wrap;
}

.trigger-chip {
  display: inline-flex;
  align-items: center;
  padding: 1px 8px;
  border-radius: var(--radius-xs);
  font-size: 11px;
  line-height: 1.6;
  color: var(--info);
  background: var(--info-soft);
  border: 1px solid rgba(56, 209, 230, 0.22);
  white-space: nowrap;
  max-width: 100%;
  overflow: hidden;
  text-overflow: ellipsis;
}

.trigger-chip--disabled {
  color: var(--text-faint);
  background: var(--surface-2);
  border-color: var(--border);
  text-decoration: line-through;
}

.trigger-chip--manual {
  color: var(--text-muted);
  background: var(--surface-2);
  border-color: var(--border);
}

/* 操作 */
.cell-actions {
  display: flex;
  gap: 7px;
  justify-content: flex-end;
}

/* ---------------- 暂停对话框 ---------------- */
.pause-dialog {
  display: flex;
  flex-direction: column;
  gap: 10px;
}

.pause-dialog__affected {
  font-size: 12.5px;
  color: var(--text-muted);
  margin-bottom: 2px;
}

.pause-option {
  display: flex;
  align-items: flex-start;
  gap: 10px;
  padding: 12px 14px;
  border: 1px solid var(--border);
  border-radius: var(--radius-md);
  background: var(--surface-2);
  cursor: pointer;
  transition: var(--transition-fast);
}

.pause-option:hover {
  border-color: var(--accent-line);
}

.pause-option--active {
  border-color: var(--accent-line);
  background: var(--accent-soft);
  box-shadow: var(--shadow-glow);
}

.pause-option input {
  margin-top: 3px;
  accent-color: var(--accent);
}

.pause-option__body {
  display: flex;
  flex-direction: column;
  gap: 3px;
}

.pause-option__title {
  font-size: 13.5px;
  font-weight: 600;
  color: var(--text-strong);
}

.pause-option--active .pause-option__title {
  color: var(--accent);
}

.pause-option__desc {
  font-size: 12px;
  color: var(--text-muted);
}

.pause-dialog__time {
  display: flex;
  flex-direction: column;
  gap: 6px;
  padding: 12px 14px;
  border: 1px dashed var(--border-strong);
  border-radius: var(--radius-md);
}

.pause-dialog__time-label {
  font-size: 12.5px;
  color: var(--text-muted);
}

/* 尺寸微调：底子在 .fd-input（styles/shared.css） */
.pause-dialog__input {
  padding: 8px 12px;
  border-radius: var(--radius-md);
  color-scheme: inherit;
}

/* ---------------- 骨架 / 加载 / 错误 ---------------- */
.skeleton {
  display: flex;
  flex-direction: column;
}

.skeleton__row {
  display: flex;
  gap: 14px;
  align-items: center;
  padding: 15px 20px;
  border-bottom: 1px solid var(--border);
}

.skeleton__row:last-child {
  border-bottom: none;
}

.skeleton__bar {
  height: 13px;
  border-radius: var(--radius-xs);
  background: linear-gradient(100deg, var(--surface-2) 40%, var(--surface-3) 50%, var(--surface-2) 60%);
  background-size: 200% 100%;
  animation: sk-shimmer 1.4s ease-in-out infinite;
  animation-delay: calc(var(--fd-i, 0) * 110ms);
}

.skeleton__bar--name {
  width: 150px;
}

.skeleton__bar--desc {
  flex: 1;
}

.skeleton__bar--short {
  width: 80px;
}

.skeleton__bar--mid {
  width: 120px;
}

.skeleton__bar--actions {
  width: 160px;
}

@keyframes sk-shimmer {
  to {
    background-position: -200% 0;
  }
}

.table-loading {
  display: flex;
  align-items: center;
  gap: 8px;
  justify-content: center;
  padding: 22px 0;
  color: var(--text-muted);
  font-size: 13px;
}

.table-error {
  display: flex;
  align-items: center;
  gap: 12px;
  padding: 20px;
  color: var(--danger);
  font-size: 13.5px;
}
</style>
