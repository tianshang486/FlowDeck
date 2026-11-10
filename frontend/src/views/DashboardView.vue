<script setup lang="ts">
/* ============================================================
   DashboardView：调度总览仪表盘（路由 /）
   - 4 张 StatCard（staggered）：今日运行 / 今日成功率 / 运行中 / 近 7 天
   - 失败榜表格（流水线与 Run 均可跳转；空态为绿色安抚文案）
   - 未来 24h 竖向执行时间线（临近 1h 琥珀高亮）
   - 30s 自动刷新（页面不可见暂停；静默增量更新无闪烁）
   ============================================================ */
import { computed, onBeforeUnmount, onMounted, ref } from 'vue'
import { useI18n } from 'vue-i18n'
import { getDashboardSummary, getPipelines } from '../api/client'
import type { DashboardSummary } from '../api/types'
import { useAppStore } from '../stores/app'
import { useToast } from '../components/Toast'
import PageHeader from '../components/PageHeader.vue'
import StatCard from '../components/StatCard.vue'
import Card from '../components/Card.vue'
import Empty from '../components/Empty.vue'
import Btn from '../components/Btn.vue'
import Spinner from '../components/Spinner.vue'
import { formatDuration, formatNumber, formatRelative } from '../composables/format'

const appStore = useAppStore()
const toast = useToast()
const { t, locale } = useI18n()

/* ---------------- 数据：优先真实接口，失败回退演示数据 ---------------- */

const summary = ref<DashboardSummary | null>(null)
const loading = ref(true)
const demoMode = ref(false)

/** pipeline_id/trigger_id → trigger 显示名（仅用于时间线展示） */
const triggerNames = ref(new Map<string, string>())

/** 后端不可达时的演示数据（展示设计语言用） */
const MOCK_SUMMARY: DashboardSummary = {
  today: { total: 47, succeeded: 41, failed: 3, running: 2, skipped: 1 },
  week: { total: 312, succeeded: 291, failed: 14, running: 2, skipped: 5 },
  recent_failed: [
    {
      id: 912,
      pipeline_id: 'demo_flaky',
      trigger_id: null,
      status: 'failed',
      start_time: new Date(Date.now() - 26 * 60_000).toISOString(),
      end_time: new Date(Date.now() - 26 * 60_000 + 4_000).toISOString(),
      duration: 4.2,
      reason: 'manual',
      error: 'ValueError: 模拟故障：随机数命中失败分支 (0.63 > 0.5)',
    },
    {
      id: 908,
      pipeline_id: 'demo_timeout',
      trigger_id: 'every-min',
      status: 'failed',
      start_time: new Date(Date.now() - 3 * 3_600_000).toISOString(),
      end_time: new Date(Date.now() - 3 * 3_600_000 + 1_000).toISOString(),
      duration: 1.0,
      reason: 'scheduled',
      error: 'TimeoutError: 任务执行超过 timeout_seconds=1s，已中断',
    },
  ],
  upcoming: [
    {
      pipeline_id: 'demo_heartbeat',
      name: 'Demo Heartbeat',
      trigger_id: 'every_30s',
      next_run_time: new Date(Date.now() + 23 * 60_000).toISOString(),
    },
    {
      pipeline_id: 'demo_report',
      name: 'Demo Report',
      trigger_id: 'daily_8am',
      next_run_time: new Date(Date.now() + 5.5 * 3_600_000).toISOString(),
    },
    {
      pipeline_id: 'demo_etl',
      name: 'Demo Etl',
      trigger_id: 'every-6h',
      next_run_time: new Date(Date.now() + 16 * 3_600_000).toISOString(),
    },
  ],
}

/** 静默刷新：不置 loading，数据到达后原位替换（无闪烁） */
async function loadSummary(silent: boolean): Promise<void> {
  if (!silent) loading.value = true
  appStore.begin()
  try {
    summary.value = await getDashboardSummary()
    demoMode.value = false
  } catch (error) {
    if (!silent) {
      // 仅首屏回退演示数据，后续静默刷新失败保持旧数据
      summary.value = MOCK_SUMMARY
      demoMode.value = true
      if ((error as { status?: number }).status === 401) {
        toast.warning(t('dashboard.authRequired'))
      }
    }
  } finally {
    loading.value = false
    appStore.end()
  }
}

/** 拉一次流水线列表，建立 trigger 显示名映射（会话内基本不变） */
async function loadTriggerNames(): Promise<void> {
  try {
    const { pipelines } = await getPipelines()
    const map = new Map<string, string>()
    for (const pipeline of pipelines) {
      for (const trigger of pipeline.triggers) {
        map.set(`${pipeline.id}/${trigger.id}`, trigger.name)
      }
    }
    triggerNames.value = map
  } catch {
    /* 拿不到名称时回退显示 trigger_id */
  }
}

function triggerLabel(pipelineId: string, triggerId: string): string {
  return triggerNames.value.get(`${pipelineId}/${triggerId}`) ?? triggerId
}

/* ---------------- 30s 自动刷新（不可见暂停 / 回到可见补刷） ---------------- */

const nowMs = ref(Date.now())

function onTimerTick(): void {
  nowMs.value = Date.now()
  if (document.hidden) return
  void loadSummary(true)
}

function onVisibilityChange(): void {
  if (!document.hidden) {
    nowMs.value = Date.now()
    void loadSummary(true)
  }
}

let timer: number | undefined

onMounted(() => {
  timer = window.setInterval(onTimerTick, 30_000)
  document.addEventListener('visibilitychange', onVisibilityChange)
  void loadSummary(false)
  void loadTriggerNames()
})

onBeforeUnmount(() => {
  if (timer !== undefined) window.clearInterval(timer)
  document.removeEventListener('visibilitychange', onVisibilityChange)
})

/* ---------------- 指标卡 ---------------- */

const today = computed(() => summary.value?.today ?? null)

const successRate = computed(() => {
  const bucket = today.value
  if (!bucket || bucket.total === 0) return '—'
  // 成功率分母排除 skipped：跳过是主动放弃（暂停/并发放弃等），既非成功也非失败，
  // 计入分母会把成功率往 0 拉（大量暂停时尤其失真）
  const finished = bucket.total - bucket.skipped
  if (finished <= 0) return '—'
  return `${Math.round((bucket.succeeded / finished) * 100)}`
})

const todayTrend = computed(() => {
  const bucket = today.value
  if (!bucket) return undefined
  return t('common.trendOkFail', { ok: bucket.succeeded, failed: bucket.failed })
})

const successTrend = computed(() => {
  const bucket = today.value
  if (!bucket) return undefined
  return t('dashboard.trendSuccess', { ok: bucket.succeeded, skipped: bucket.skipped })
})

const runningTrend = computed(() => {
  const bucket = today.value
  if (!bucket) return undefined
  return bucket.running > 0 ? t('dashboard.trendLive') : t('dashboard.trendIdle')
})

const weekTrend = computed(() => {
  const week = summary.value?.week
  if (!week) return undefined
  return t('dashboard.trendWeek', { n: (week.total / 7).toFixed(1) })
})

/* ---------------- 失败榜 ---------------- */

const recentFailed = computed(() => summary.value?.recent_failed ?? [])

/* ---------------- 未来 24h 时间线 ---------------- */

const upcoming = computed(() =>
  (summary.value?.upcoming ?? [])
    .slice()
    .sort((a, b) => a.next_run_time.localeCompare(b.next_run_time)),
)

const pad = (n: number) => String(n).padStart(2, '0')

/** ISO → "MM-DD HH:mm"（等宽展示用） */
function clock(iso: string): string {
  const date = new Date(iso)
  if (Number.isNaN(date.getTime())) return '—'
  return `${pad(date.getMonth() + 1)}-${pad(date.getDate())} ${pad(date.getHours())}:${pad(date.getMinutes())}`
}

/** 相对时间（依赖 nowMs 以便定时重算） */
function relative(iso: string): string {
  void nowMs.value
  return formatRelative(iso)
}

/** 1 小时内即将执行 → 临近高亮 */
function isSoon(iso: string): boolean {
  const time = new Date(iso).getTime()
  return Number.isFinite(time) && time - nowMs.value <= 60 * 60_000
}

const todayText = computed(() =>
  new Date().toLocaleDateString(locale.value === 'zh-CN' ? 'zh-CN' : 'en-US', {
    year: 'numeric',
    month: 'long',
    day: 'numeric',
    weekday: 'long',
  }),
)
</script>

<template>
  <div>
    <PageHeader :title="t('dashboard.title')" :subtitle="`${todayText} · ${t('dashboard.consoleCenter')}`">
      <template #actions>
        <span
          v-if="demoMode"
          class="demo-chip"
          :title="t('dashboard.demoDataTitle')"
        >
          {{ t('dashboard.demoData') }}
        </span>
        <Btn size="sm" @click="loadSummary(false)">
          <span v-if="loading">{{ t('common.refreshing') }}</span>
          <span v-else>{{ t('common.refresh') }}</span>
        </Btn>
      </template>
    </PageHeader>

    <!-- ======== 指标卡（staggered 揭示） ======== -->
    <section class="stats-grid">
      <StatCard
        :index="0"
        :label="t('dashboard.todayRuns')"
        :value="loading ? '' : formatNumber(today?.total)"
        :loading="loading"
        tone="accent"
        :trend="todayTrend"
      />
      <StatCard
        :index="1"
        :label="t('dashboard.successRate')"
        :value="loading ? '' : successRate"
        :unit="successRate === '—' ? '' : '%'"
        :loading="loading"
        tone="success"
        :trend="successTrend"
      />
      <StatCard
        :index="2"
        :label="t('status.running')"
        :value="loading ? '' : formatNumber(today?.running)"
        :loading="loading"
        tone="warning"
        :trend="runningTrend"
        :trend-dir="today && today.running > 0 ? 'up' : 'flat'"
      />
      <StatCard
        :index="3"
        :label="t('dashboard.weekRuns')"
        :value="loading ? '' : formatNumber(summary?.week.total)"
        :loading="loading"
        tone="info"
        :trend="weekTrend"
      />
    </section>

    <!-- ======== 双栏内容 ======== -->
    <section class="content-grid">
      <!-- 失败榜 -->
      <Card :title="t('dashboard.failBoardTitle')" :subtitle="t('dashboard.failBoardSubtitle')" :padded="false">
        <div v-if="loading" class="list-loading">
          <Spinner :size="15" /> {{ t('common.loading') }}
        </div>
        <table v-else-if="recentFailed.length" class="fail-table">
          <thead>
            <tr>
              <th>{{ t('pipelines.colPipeline') }}</th>
              <th class="fail-table__col-run">Run</th>
              <th>{{ t('common.startTime') }}</th>
              <th class="fail-table__col-duration">{{ t('common.duration') }}</th>
              <th>{{ t('dashboard.colError') }}</th>
            </tr>
          </thead>
          <tbody>
            <tr v-for="run in recentFailed" :key="run.id">
              <td>
                <RouterLink
                  class="fail-table__pipeline"
                  :to="`/pipelines/${run.pipeline_id}`"
                  :title="run.pipeline_id"
                >
                  {{ run.pipeline_id }}
                </RouterLink>
              </td>
              <td>
                <RouterLink class="fail-table__run" :to="`/runs/${run.id}`">
                  #{{ run.id }}
                </RouterLink>
              </td>
              <td>
                <span class="fail-table__mono" :title="run.start_time">
                  {{ clock(run.start_time) }}
                </span>
              </td>
              <td>
                <span class="fail-table__mono fail-table__mono--dim">
                  {{ formatDuration(run.duration) }}
                </span>
              </td>
              <td class="fail-table__error-cell">
                <span class="fail-table__error" :title="run.error ?? ''">
                  {{ run.error ?? '—' }}
                </span>
              </td>
            </tr>
          </tbody>
        </table>
        <div v-else class="all-clear">
          <svg class="all-clear__icon" viewBox="0 0 24 24" fill="none" aria-hidden="true">
            <circle cx="12" cy="12" r="9.5" class="all-clear__ring" />
            <path
              d="M7.5 12.5 L10.5 15.5 L16.5 9"
              class="all-clear__check"
              stroke-linecap="round"
              stroke-linejoin="round"
            />
          </svg>
          <p class="all-clear__title">{{ t('dashboard.allClearTitle') }}</p>
          <p class="all-clear__desc">{{ t('dashboard.allClearDesc') }}</p>
        </div>
      </Card>

      <!-- 未来 24h 执行时间线 -->
      <Card :title="t('dashboard.upcomingTitle')" :subtitle="t('dashboard.upcomingSubtitle')" :padded="false">
        <div v-if="loading" class="list-loading">
          <Spinner :size="15" /> {{ t('common.loading') }}
        </div>
        <ul v-else-if="upcoming.length" class="timeline">
          <li
            v-for="item in upcoming"
            :key="`${item.pipeline_id}-${item.trigger_id}-${item.next_run_time}`"
            class="tl-item"
            :class="{ 'tl-item--soon': isSoon(item.next_run_time) }"
          >
            <span class="tl-item__node" aria-hidden="true" />
            <span class="tl-item__clock" :title="item.next_run_time">
              {{ clock(item.next_run_time) }}
            </span>
            <span class="tl-item__rel">{{ relative(item.next_run_time) }}</span>
            <RouterLink
              class="tl-item__name"
              :to="`/pipelines/${item.pipeline_id}`"
              :title="item.pipeline_id"
            >
              {{ item.name }}
            </RouterLink>
            <span class="tl-item__trigger" :title="t('dashboard.triggerTitle', { id: item.trigger_id })">
              {{ triggerLabel(item.pipeline_id, item.trigger_id) }}
            </span>
          </li>
        </ul>
        <Empty
          v-else
          :title="t('dashboard.emptyTitle')"
          :description="t('dashboard.emptyDesc')"
        />
      </Card>
    </section>
  </div>
</template>

<style scoped>
.demo-chip {
  display: inline-flex;
  align-items: center;
  padding: 3px 10px;
  border-radius: var(--radius-pill);
  border: 1px dashed var(--accent-line);
  color: var(--accent);
  background: var(--accent-soft);
  font-size: 12px;
}

.stats-grid {
  display: grid;
  grid-template-columns: repeat(auto-fit, minmax(220px, 1fr));
  gap: 16px;
  margin-bottom: 18px;
}

.content-grid {
  display: grid;
  grid-template-columns: repeat(auto-fit, minmax(420px, 1fr));
  gap: 16px;
  align-items: start;
}

.list-loading {
  display: flex;
  align-items: center;
  gap: 8px;
  padding: 28px 0;
  justify-content: center;
  color: var(--text-muted);
  font-size: 13px;
}

/* ---------- 失败榜 ---------- */

.fail-table {
  width: 100%;
  table-layout: fixed;
}

/* 兜底：任何未单独处理的单元格内容一律在列内截断，不侵入邻列 */
.fail-table td {
  overflow: hidden;
}

.fail-table__col-run {
  width: 70px;
}

.fail-table__col-duration {
  width: 76px;
}

.fail-table th:first-child {
  width: 150px;
}

.fail-table th:nth-child(3) {
  width: 104px;
}

.fail-table__pipeline,
.fail-table__run {
  display: inline-block;
  max-width: 100%;
  overflow: hidden;
  white-space: nowrap;
  text-overflow: ellipsis;
  vertical-align: bottom;
  font-family: var(--font-mono);
  font-size: 12.5px;
  font-variant-numeric: tabular-nums;
  color: var(--text);
}

.fail-table__pipeline:hover,
.fail-table__run:hover {
  color: var(--accent);
  text-decoration: underline;
  text-underline-offset: 3px;
}

.fail-table__run {
  color: var(--info);
}

.fail-table__mono {
  display: block;
  overflow: hidden;
  font-family: var(--font-mono);
  font-size: 12.5px;
  font-variant-numeric: tabular-nums;
  white-space: nowrap;
  text-overflow: ellipsis;
}

.fail-table__mono--dim {
  color: var(--text-muted);
}

.fail-table__error {
  display: block;
  font-size: 12px;
  color: var(--text-muted);
  white-space: nowrap;
  overflow: hidden;
  text-overflow: ellipsis;
}

/* 绿色安抚空态 */
.all-clear {
  display: flex;
  flex-direction: column;
  align-items: center;
  text-align: center;
  padding: 36px 24px 32px;
}

.all-clear__icon {
  width: 44px;
  height: 44px;
  margin-bottom: 12px;
}

.all-clear__ring {
  stroke: var(--success);
  stroke-width: 1.6;
  fill: var(--success-soft);
}

.all-clear__check {
  stroke: var(--success);
  stroke-width: 2;
  fill: none;
}

.all-clear__title {
  font-family: var(--font-display);
  font-size: 15px;
  font-weight: 600;
  color: var(--success);
}

.all-clear__desc {
  margin-top: 4px;
  font-size: 12.5px;
  color: var(--text-muted);
}

/* ---------- 未来 24h 时间线 ---------- */

.timeline {
  position: relative;
  padding: 8px 20px 12px 20px;
}

/* 左侧细线 */
.timeline::before {
  content: '';
  position: absolute;
  left: 27px;
  top: 18px;
  bottom: 18px;
  width: 1.5px;
  background: linear-gradient(
    180deg,
    var(--accent-line),
    var(--border-strong) 70%
  );
}

.tl-item {
  position: relative;
  display: grid;
  grid-template-columns: 15px 86px 74px 1fr auto;
  align-items: center;
  gap: 10px;
  padding: 8px 0;
}

.tl-item__node {
  position: relative;
  z-index: 1;
  width: 9px;
  height: 9px;
  margin: 0 auto;
  border-radius: 50%;
  background: var(--surface-3);
  border: 1.5px solid var(--text-faint);
  transition: var(--transition-fast);
}

/* 临近 1 小时：琥珀高亮 + 呼吸 */
.tl-item--soon .tl-item__node {
  background: var(--accent);
  border-color: var(--accent-strong);
  box-shadow: 0 0 10px rgba(245, 165, 36, 0.55);
  animation: fd-pulse 1.8s ease-out infinite;
}

.tl-item__clock {
  font-family: var(--font-mono);
  font-size: 12.5px;
  font-variant-numeric: tabular-nums;
  color: var(--text);
  white-space: nowrap;
}

.tl-item--soon .tl-item__clock {
  color: var(--accent);
  font-weight: 600;
}

.tl-item__rel {
  font-size: 12px;
  color: var(--text-muted);
  white-space: nowrap;
}

.tl-item--soon .tl-item__rel {
  color: var(--accent);
}

.tl-item__name {
  font-size: 13px;
  font-weight: 500;
  color: var(--text);
  white-space: nowrap;
  overflow: hidden;
  text-overflow: ellipsis;
}

.tl-item__name:hover {
  color: var(--accent);
  text-decoration: underline;
  text-underline-offset: 3px;
}

.tl-item__trigger {
  font-family: var(--font-mono);
  font-size: 11.5px;
  color: var(--text-faint);
  white-space: nowrap;
  padding: 2px 9px;
  border: 1px solid var(--border);
  border-radius: var(--radius-pill);
  background: var(--surface-2);
}
</style>
