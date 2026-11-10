<script setup lang="ts">
/* ============================================================
   RunHistoryTable：某流水线的运行历史（分页 + 状态筛选 + 30s 自刷新）
   - 页大小 15，上一页/下一页 + 总数
   - 列：状态 / 开始时间(等宽) / 耗时 / 触发来源(scheduled=定时, api=手动) / 触发器
   - 行点击 → 运行详情；页面不可见时暂停自动刷新
   ============================================================ */
import { onBeforeUnmount, onMounted, ref, watch } from 'vue'
import { useRouter } from 'vue-router'
import { useI18n } from 'vue-i18n'
import { getRuns } from '../../api/client'
import type { Run, RunStatus } from '../../api/types'
import { formatDateTime, formatDuration } from '../../composables/format'
import { useAppStore } from '../../stores/app'
import StatusBadge from '../StatusBadge.vue'
import Empty from '../Empty.vue'
import Btn from '../Btn.vue'
import Spinner from '../Spinner.vue'

const props = withDefaults(
  defineProps<{
    pipelineId?: string
    pageSize?: number
  }>(),
  {
    pipelineId: undefined,
    pageSize: 15,
  },
)

const router = useRouter()
const appStore = useAppStore()
const { t } = useI18n()

const items = ref<Run[]>([])
const total = ref(0)
const page = ref(1)
const statusFilter = ref<'' | RunStatus>('')
const loading = ref(false)
const loadError = ref<string | null>(null)

const totalPages = ref(1)

// label 为词表 key（detail.filterAll / status.*）
const STATUS_OPTIONS: { value: '' | RunStatus; label: string }[] = [
  { value: '', label: 'detail.filterAll' },
  { value: 'succeeded', label: 'status.succeeded' },
  { value: 'failed', label: 'status.failed' },
  { value: 'running', label: 'status.running' },
  { value: 'pending', label: 'status.pending' },
  { value: 'skipped', label: 'status.skipped' },
]

/** 触发来源文案 */
function reasonText(reason: string | null): string {
  if (reason === 'scheduled') return t('detail.reasonScheduled')
  if (reason === 'api') return t('common.manual')
  return reason ?? '—'
}

function triggerText(triggerId: string | null): string {
  if (!triggerId) return '—'
  return triggerId === '_manual' ? t('common.manual') : triggerId
}

async function load(): Promise<void> {
  loading.value = true
  loadError.value = null
  appStore.begin()
  try {
    const data = await getRuns({
      pipeline_id: props.pipelineId,
      status: statusFilter.value === '' ? undefined : statusFilter.value,
      page: page.value,
      page_size: props.pageSize,
    })
    items.value = data.items
    total.value = data.total
    totalPages.value = Math.max(1, Math.ceil(data.total / props.pageSize))
    // 删除导致页码越界时回落
    if (items.value.length === 0 && page.value > 1) {
      page.value -= 1
      await load()
    }
  } catch (error) {
    loadError.value = (error as Error).message || t('detail.historyLoadFailed')
  } finally {
    loading.value = false
    appStore.end()
  }
}

function onStatusChange(event: Event): void {
  statusFilter.value = (event.target as HTMLSelectElement).value as '' | RunStatus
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

/* ---- 30s 自动刷新（页面不可见时跳过；回到可见立即补刷） ---- */

function onTimerTick(): void {
  if (document.hidden) return
  void load()
}

function onVisibilityChange(): void {
  if (!document.hidden) void load()
}

let timer: number | undefined

onMounted(() => {
  timer = window.setInterval(onTimerTick, 30_000)
  document.addEventListener('visibilitychange', onVisibilityChange)
  void load()
})

onBeforeUnmount(() => {
  if (timer !== undefined) window.clearInterval(timer)
  document.removeEventListener('visibilitychange', onVisibilityChange)
})

/* pipeline 切换时重置 */
watch(
  () => props.pipelineId,
  () => {
    page.value = 1
    statusFilter.value = ''
    void load()
  },
)
</script>

<template>
  <div class="rh">
    <!-- 工具行：状态筛选 + 总数 -->
    <div class="rh__toolbar">
      <label class="rh__filter">
        <span class="rh__filter-label">{{ t('pipelines.colStatus') }}</span>
        <select class="rh__select" :value="statusFilter" @change="onStatusChange">
          <option v-for="opt in STATUS_OPTIONS" :key="opt.value" :value="opt.value">
            {{ t(opt.label) }}
          </option>
        </select>
      </label>
      <span class="rh__total">{{ t('detail.totalPrefix') }}<strong class="rh__total-num">{{ total }}</strong>{{ t('detail.totalSuffix') }}</span>
      <div class="rh__pager">
        <Btn size="sm" :disabled="page <= 1 || loading" @click="prevPage">{{ t('detail.prevPage') }}</Btn>
        <span class="rh__page-indicator">
          {{ page }} / {{ totalPages }}
        </span>
        <Btn size="sm" :disabled="page >= totalPages || loading" @click="nextPage">{{ t('detail.nextPage') }}</Btn>
      </div>
    </div>

    <!-- 表体 -->
    <div v-if="loading" class="rh__loading"><Spinner :size="15" /> {{ t('common.loading') }}</div>
    <p v-else-if="loadError" class="rh__error">{{ loadError }}</p>
    <Empty
      v-else-if="!items.length"
      :title="t('detail.noRunsTitle')"
      :description="statusFilter ? t('detail.noRunsFiltered') : t('detail.noRunsYet')"
    />
    <table v-else class="rh__table">
      <thead>
        <tr>
          <th class="rh__col-status">{{ t('pipelines.colStatus') }}</th>
          <th class="rh__col-start">{{ t('common.startTime') }}</th>
          <th class="rh__col-duration">{{ t('common.duration') }}</th>
          <th class="rh__col-reason">{{ t('detail.colReason') }}</th>
          <th>{{ t('pipelines.colTriggers') }}</th>
        </tr>
      </thead>
      <tbody>
        <tr v-for="run in items" :key="run.id" class="rh__row" @click="openRun(run)">
          <td><StatusBadge :status="run.status" /></td>
          <td>
            <span class="rh__mono" :title="formatDateTime(run.start_time)">
              {{ formatDateTime(run.start_time) }}
            </span>
          </td>
          <td><span class="rh__mono rh__mono--dim">{{ formatDuration(run.duration) }}</span></td>
          <td>
            <span
              class="rh__reason"
              :class="run.reason === 'api' ? 'rh__reason--api' : 'rh__reason--scheduled'"
            >
              {{ reasonText(run.reason) }}
            </span>
          </td>
          <td>
            <span class="rh__mono rh__mono--dim" :title="triggerText(run.trigger_id)">{{ triggerText(run.trigger_id) }}</span>
            <span v-if="run.status === 'failed' && run.error" class="rh__fail-dot" :title="t('detail.failDotTitle')" />
          </td>
        </tr>
      </tbody>
    </table>
  </div>
</template>

<style scoped>
.rh__toolbar {
  display: flex;
  align-items: center;
  gap: 16px;
  padding: 12px 20px;
  border-bottom: 1px solid var(--border);
}

.rh__filter {
  display: flex;
  align-items: center;
  gap: 8px;
}

.rh__filter-label {
  font-size: 12px;
  color: var(--text-muted);
}

.rh__select {
  padding: 4px 8px;
  border: 1px solid var(--border-strong);
  border-radius: var(--radius-sm);
  background: var(--surface-2);
  color: var(--text);
  font-size: 12.5px;
  cursor: pointer;
  transition: border-color var(--transition-fast);
}

.rh__select:hover,
.rh__select:focus {
  outline: none;
  border-color: var(--accent-line);
}

.rh__total {
  font-size: 12.5px;
  color: var(--text-muted);
}

.rh__total-num {
  font-family: var(--font-mono);
  color: var(--accent);
  font-weight: 700;
}

.rh__pager {
  margin-left: auto;
  display: flex;
  align-items: center;
  gap: 10px;
}

.rh__page-indicator {
  font-family: var(--font-mono);
  font-size: 12.5px;
  color: var(--text-muted);
  font-variant-numeric: tabular-nums;
}

.rh__loading {
  display: flex;
  align-items: center;
  gap: 8px;
  justify-content: center;
  padding: 26px 0;
  color: var(--text-muted);
  font-size: 13px;
}

.rh__error {
  padding: 18px 20px;
  color: var(--danger);
  font-size: 13px;
}

.rh__table {
  width: 100%;
  table-layout: fixed;
  font-size: 13px;
}

/* 固定布局下逐列定宽；单元格超长一律省略号截断（悬停看全文），不横向滚动 */
.rh__table th,
.rh__table td {
  overflow: hidden;
  white-space: nowrap;
  text-overflow: ellipsis;
}

.rh__col-start {
  width: 165px;
}

.rh__col-duration {
  width: 100px;
}

.rh__col-reason {
  width: 120px;
}

.rh__row {
  cursor: pointer;
}

.rh__mono {
  font-family: var(--font-mono);
  font-size: 12.5px;
  font-variant-numeric: tabular-nums;
}

.rh__mono--dim {
  color: var(--text-muted);
}

.rh__col-status {
  width: 96px;
}

.rh__reason {
  display: inline-flex;
  align-items: center;
  padding: 1px 9px;
  border-radius: var(--radius-pill);
  font-size: 12px;
  line-height: 1.5;
}

.rh__reason--scheduled {
  color: var(--info);
  background: var(--info-soft);
  border: 1px solid rgba(56, 209, 230, 0.28);
}

.rh__reason--api {
  color: var(--warning);
  background: var(--warning-soft);
  border: 1px solid var(--accent-line);
}

/* 行内失败小标记 */
.rh__fail-dot {
  display: inline-block;
  width: 6px;
  height: 6px;
  margin-left: 6px;
  border-radius: 50%;
  background: var(--danger);
  vertical-align: middle;
}
</style>
