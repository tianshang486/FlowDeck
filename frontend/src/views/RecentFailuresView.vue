<script setup lang="ts">
/* ============================================================
   RecentFailuresView：跨流水线「最近报错」只读列表（路由 /failures）
   - 固定 status=failed，按开始时间倒序；时间窗口 24h / 7 天
   - 按流水线过滤；行点击进入运行详情
   - 复用 /api/runs 查询能力（since_hours + status + pipeline_id）
   - 不做批量重跑/通知重试等写操作：先保证「出问题第一眼能看到」
   ============================================================ */
import { computed, onMounted, ref } from 'vue'
import { useRouter } from 'vue-router'
import { useI18n } from 'vue-i18n'
import { getPipelines, getRuns } from '../api/client'
import type { PipelineListItem, Run } from '../api/types'
import { formatDateTime } from '../composables/format'
import { useAppStore } from '../stores/app'
import PageHeader from '../components/PageHeader.vue'
import Card from '../components/Card.vue'
import Empty from '../components/Empty.vue'
import Btn from '../components/Btn.vue'
import Spinner from '../components/Spinner.vue'

const router = useRouter()
const appStore = useAppStore()
const { t } = useI18n()

/* ---------------- 查询条件 ---------------- */

const WINDOWS = [
  { value: 24, labelKey: 'failures.window24h' },
  { value: 168, labelKey: 'failures.window7d' },
]

const windowHours = ref(24)
const pipelineFilter = ref('')
const pageSize = 20

const pipelines = ref<PipelineListItem[]>([])
const items = ref<Run[]>([])
const total = ref(0)
const page = ref(1)
const loading = ref(false)
const loadError = ref<string | null>(null)

const totalPages = computed(() => Math.max(1, Math.ceil(total.value / pageSize)))

/** 流水线显示名（未注册的流水线回退 id） */
const pipelineNames = computed(() => {
  const map = new Map<string, string>()
  for (const pipeline of pipelines.value) map.set(pipeline.id, pipeline.name)
  return map
})

/** 过滤下拉：注册中的流水线 + 当前列表里出现但已不在注册表的 id */
const pipelineOptions = computed(() => {
  const options = pipelines.value.map((pipeline) => ({
    id: pipeline.id,
    label: `${pipeline.name}（${pipeline.id}）`,
  }))
  for (const run of items.value) {
    if (!pipelineNames.value.has(run.pipeline_id)) {
      options.push({ id: run.pipeline_id, label: run.pipeline_id })
    }
  }
  return options
})

function pipelineLabel(pipelineId: string): string {
  return pipelineNames.value.get(pipelineId) ?? pipelineId
}

function reasonText(reason: string | null): string {
  if (reason === 'scheduled') return t('detail.reasonScheduled')
  if (reason === 'api') return t('common.manual')
  if (reason === 'rerun') return t('failures.reasonRerun')
  if (reason === 'backfill') return t('failures.reasonBackfill')
  if (reason === 'missed') return t('failures.reasonMissed')
  return reason || '—'
}

function errorText(run: Run): string {
  return run.failed_task_error || run.error || '—'
}

/* ---------------- 加载 ---------------- */

async function loadPipelines(): Promise<void> {
  try {
    pipelines.value = (await getPipelines()).pipelines
  } catch {
    /* 名称映射失败时降级显示 pipeline_id */
  }
}

async function load(): Promise<void> {
  loading.value = true
  loadError.value = null
  appStore.begin()
  try {
    const data = await getRuns({
      status: 'failed',
      since_hours: windowHours.value,
      pipeline_id: pipelineFilter.value || undefined,
      page: page.value,
      page_size: pageSize,
    })
    items.value = data.items
    total.value = data.total
    // 页码越界（筛选/窗口变化导致数量变少）时回落到最后一页
    if (items.value.length === 0 && page.value > 1) {
      page.value = Math.max(1, Math.min(page.value - 1, totalPages.value))
      await load()
    }
  } catch (error) {
    loadError.value = (error as Error).message || t('failures.loadFailed')
  } finally {
    loading.value = false
    appStore.end()
  }
}

function pickWindow(value: number): void {
  if (windowHours.value === value) return
  windowHours.value = value
  page.value = 1
  void load()
}

function onPipelineChange(event: Event): void {
  pipelineFilter.value = (event.target as HTMLSelectElement).value
  page.value = 1
  void load()
}

function prevPage(): void {
  if (page.value > 1) {
    page.value -= 1
    void load()
  }
}

function nextPage(): void {
  if (page.value < totalPages.value) {
    page.value += 1
    void load()
  }
}

function openRun(run: Run): void {
  void router.push(`/runs/${run.id}`)
}

onMounted(() => {
  void loadPipelines()
  void load()
})
</script>

<template>
  <div>
    <PageHeader :title="t('failures.title')" :subtitle="t('failures.subtitle')">
      <template #actions>
        <Btn size="sm" :disabled="loading" @click="load()">
          {{ loading ? t('common.refreshing') : t('common.refresh') }}
        </Btn>
      </template>
    </PageHeader>

    <Card :padded="false">
      <!-- 工具行：时间窗口 / 流水线过滤 / 总数 / 分页 -->
      <div class="rf__toolbar">
        <div class="rf__windows">
          <button
            v-for="opt in WINDOWS"
            :key="opt.value"
            class="rf__window"
            :class="{ 'rf__window--active': windowHours === opt.value }"
            @click="pickWindow(opt.value)"
          >
            {{ t(opt.labelKey) }}
          </button>
        </div>
        <label class="rf__filter">
          <span class="rf__filter-label">{{ t('failures.colPipeline') }}</span>
          <select class="rf__select" :value="pipelineFilter" @change="onPipelineChange">
            <option value="">{{ t('failures.allPipelines') }}</option>
            <option v-for="opt in pipelineOptions" :key="opt.id" :value="opt.id">
              {{ opt.label }}
            </option>
          </select>
        </label>
        <span class="rf__total">{{ total }}</span>
        <div class="rf__pager">
          <Btn size="sm" :disabled="page <= 1 || loading" @click="prevPage">
            {{ t('detail.prevPage') }}
          </Btn>
          <span class="rf__page">{{ page }} / {{ totalPages }}</span>
          <Btn size="sm" :disabled="page >= totalPages || loading" @click="nextPage">
            {{ t('detail.nextPage') }}
          </Btn>
        </div>
      </div>

      <div v-if="loading" class="rf__loading"><Spinner :size="15" /> {{ t('common.loading') }}</div>
      <p v-else-if="loadError" class="rf__error">{{ loadError }}</p>
      <Empty
        v-else-if="!items.length"
        :title="t('failures.emptyTitle')"
        :description="t('failures.emptyDesc')"
      />
      <div v-else class="rf__table-wrap">
        <table class="rf__table">
          <thead>
            <tr>
              <th class="rf__col-pipeline">{{ t('failures.colPipeline') }}</th>
              <th class="rf__col-trigger">{{ t('failures.colTrigger') }}</th>
              <th class="rf__col-time">{{ t('failures.colTime') }}</th>
              <th class="rf__col-task">{{ t('failures.colTask') }}</th>
              <th>{{ t('failures.colError') }}</th>
              <th class="rf__col-rerun">{{ t('failures.colReruns') }}</th>
            </tr>
          </thead>
          <tbody>
            <tr
              v-for="run in items"
              :key="run.id"
              class="rf__row"
              :title="t('failures.openRun')"
              @click="openRun(run)"
            >
              <td>
                <span class="rf__pipeline">{{ pipelineLabel(run.pipeline_id) }}</span>
                <span class="rf__pipeline-id">{{ run.pipeline_id }}</span>
              </td>
              <td>
                <span class="rf__reason">{{ reasonText(run.reason) }}</span>
                <span v-if="run.trigger_id" class="rf__trigger">{{ run.trigger_id }}</span>
              </td>
              <td>
                <span class="rf__mono" :title="run.start_time">
                  {{ formatDateTime(run.start_time) }}
                </span>
              </td>
              <td>
                <span class="rf__mono">{{ run.failed_task_id || t('failures.noTask') }}</span>
              </td>
              <td class="rf__error-cell">
                <span class="rf__error-text" :title="errorText(run)">{{ errorText(run) }}</span>
              </td>
              <td>
                <span v-if="run.rerun_count" class="rf__rerun">
                  {{ t('failures.rerunTimes', { n: run.rerun_count }) }}
                </span>
                <span v-else class="rf__rerun rf__rerun--none">{{ t('failures.rerunNone') }}</span>
              </td>
            </tr>
          </tbody>
        </table>
      </div>
    </Card>
  </div>
</template>

<style scoped>
.rf__toolbar {
  display: flex;
  align-items: center;
  gap: 16px;
  padding: 12px 20px;
  border-bottom: 1px solid var(--border);
}

.rf__windows {
  display: flex;
  gap: 4px;
  padding: 2px;
  border: 1px solid var(--border);
  border-radius: var(--radius-pill);
  background: var(--surface-2);
}

.rf__window {
  padding: 4px 12px;
  border: none;
  border-radius: var(--radius-pill);
  background: transparent;
  color: var(--text-muted);
  font-size: 12.5px;
  cursor: pointer;
  transition: var(--transition-fast);
}

.rf__window:hover {
  color: var(--text);
}

.rf__window--active {
  background: var(--accent-soft);
  color: var(--accent);
  font-weight: 600;
}

.rf__filter {
  display: flex;
  align-items: center;
  gap: 8px;
}

.rf__filter-label {
  font-size: 12px;
  color: var(--text-muted);
}

.rf__select {
  max-width: 260px;
  padding: 4px 8px;
  border: 1px solid var(--border-strong);
  border-radius: var(--radius-sm);
  background: var(--surface-2);
  color: var(--text);
  font-size: 12.5px;
  cursor: pointer;
}

.rf__select:focus {
  outline: none;
  border-color: var(--accent-line);
}

.rf__total {
  font-family: var(--font-mono);
  font-size: 12.5px;
  color: var(--text-muted);
  font-variant-numeric: tabular-nums;
}

.rf__pager {
  margin-left: auto;
  display: flex;
  align-items: center;
  gap: 10px;
}

.rf__page {
  font-family: var(--font-mono);
  font-size: 12.5px;
  color: var(--text-muted);
  font-variant-numeric: tabular-nums;
}

.rf__loading {
  display: flex;
  align-items: center;
  gap: 8px;
  justify-content: center;
  padding: 30px 0;
  color: var(--text-muted);
  font-size: 13px;
}

.rf__error {
  padding: 18px 20px;
  color: var(--danger);
  font-size: 13px;
}

.rf__table-wrap {
  overflow-x: auto;
}

.rf__table {
  width: 100%;
  table-layout: fixed;
  font-size: 13px;
}

/* 兜底：任何未单独处理的单元格内容一律在列内截断，不侵入邻列 */
.rf__table td {
  overflow: hidden;
}

.rf__col-pipeline {
  width: 190px;
}

.rf__col-trigger {
  width: 120px;
}

.rf__col-time {
  width: 150px;
}

.rf__col-task {
  width: 130px;
}

.rf__col-rerun {
  width: 96px;
}

.rf__row {
  cursor: pointer;
}

.rf__pipeline {
  display: block;
  font-weight: 500;
  color: var(--text);
  white-space: nowrap;
  overflow: hidden;
  text-overflow: ellipsis;
}

.rf__pipeline-id {
  display: block;
  font-family: var(--font-mono);
  font-size: 11.5px;
  color: var(--text-faint);
  white-space: nowrap;
  overflow: hidden;
  text-overflow: ellipsis;
}

.rf__reason {
  display: inline-flex;
  align-items: center;
  padding: 1px 9px;
  border-radius: var(--radius-pill);
  border: 1px solid var(--accent-line);
  background: var(--accent-soft);
  color: var(--warning);
  font-size: 12px;
}

.rf__trigger {
  display: block;
  margin-top: 2px;
  overflow: hidden;
  white-space: nowrap;
  text-overflow: ellipsis;
  font-family: var(--font-mono);
  font-size: 11.5px;
  color: var(--text-faint);
}

.rf__mono {
  display: block;
  overflow: hidden;
  font-family: var(--font-mono);
  font-size: 12.5px;
  font-variant-numeric: tabular-nums;
  white-space: nowrap;
  text-overflow: ellipsis;
}

.rf__error-text {
  display: block;
  font-size: 12px;
  color: var(--text-muted);
  white-space: nowrap;
  overflow: hidden;
  text-overflow: ellipsis;
}

.rf__rerun {
  font-family: var(--font-mono);
  font-size: 12px;
  color: var(--info);
  white-space: nowrap;
}

.rf__rerun--none {
  color: var(--text-faint);
}
</style>
