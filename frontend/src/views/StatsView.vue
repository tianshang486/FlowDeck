<script setup lang="ts">
/* ============================================================
   StatsView：运行统计（路由 /pipelines/:id/stats）
   - 头部：返回详情 + pipeline 标识 + 周期切换（30/90/365 天）
   - 汇总指标：总运行 / 成功率 / 平均耗时 / 最大耗时（daily+runs 计算）
   - 时长趋势折线（主线+成败分色散点）、状态分布环形（ECharts）
   - 日历热力图（纯 CSS grid，点击某日展开当日 runs 明细）
   注：后端 stats 实际返回 recent_runs（前端类型标注为 runs），
   此处做双字段兼容归一化。
   ============================================================ */
import { computed, onMounted, ref, watch } from 'vue'
import { useRoute } from 'vue-router'
import { useI18n } from 'vue-i18n'
import { getPipeline, getPipelineStats } from '../api/client'
import type { PipelineDailyStat, PipelineDetail, PipelineRunStat } from '../api/types'
import { useAppStore } from '../stores/app'
import PageHeader from '../components/PageHeader.vue'
import StatCard from '../components/StatCard.vue'
import Card from '../components/Card.vue'
import Empty from '../components/Empty.vue'
import Btn from '../components/Btn.vue'
import Spinner from '../components/Spinner.vue'
import DurationTrendChart from '../components/stats/DurationTrendChart.vue'
import StatusDonut from '../components/stats/StatusDonut.vue'
import CalendarHeatmap from '../components/stats/CalendarHeatmap.vue'
import DayRunsList from '../components/stats/DayRunsList.vue'
import { formatDuration, formatNumber } from '../composables/format'

const route = useRoute()
const appStore = useAppStore()
const { t } = useI18n()

const pipelineId = computed(() => String(route.params.id ?? ''))

/* ---------------- 周期切换 ---------------- */

const DAYS_OPTIONS = [30, 90, 365] as const
const days = ref<number>(90)

/* ---------------- pipeline 标识 ---------------- */

const pipeline = ref<PipelineDetail | null>(null)

async function loadPipeline(): Promise<void> {
  try {
    pipeline.value = await getPipeline(pipelineId.value)
  } catch {
    pipeline.value = null
  }
}

/* ---------------- 统计数据（契约兼容归一化） ---------------- */

/** 后端实际返回 recent_runs；前端类型契约写的是 runs，双字段兼容 */
interface RawStatsResponse {
  daily?: PipelineDailyStat[]
  runs?: PipelineRunStat[]
  recent_runs?: PipelineRunStat[]
}

const daily = ref<PipelineDailyStat[]>([])
const runs = ref<PipelineRunStat[]>([])
const statsLoading = ref(true)
const loadError = ref<string | null>(null)

let statsAbort: AbortController | null = null

async function loadStats(): Promise<void> {
  statsAbort?.abort()
  const controller = new AbortController()
  statsAbort = controller
  statsLoading.value = true
  loadError.value = null
  selectedDate.value = null
  appStore.begin()
  try {
    const raw = (await getPipelineStats(
      pipelineId.value,
      days.value,
      controller.signal,
    )) as unknown as RawStatsResponse
    daily.value = Array.isArray(raw.daily) ? raw.daily : []
    runs.value = raw.recent_runs ?? raw.runs ?? []
  } catch (error) {
    if ((error as { name?: string }).name === 'AbortError') return
    loadError.value = (error as Error).message || t('stats.loadFailed')
  } finally {
    statsLoading.value = false
    appStore.end()
  }
}

onMounted(() => {
  void loadPipeline()
  void loadStats()
})

watch(pipelineId, () => {
  pipeline.value = null
  void loadPipeline()
  void loadStats()
})

watch(days, () => {
  void loadStats()
})

/* ---------------- 周期内过滤 ---------------- */

const pad = (n: number) => String(n).padStart(2, '0')

function dateKey(date: Date): string {
  return `${date.getFullYear()}-${pad(date.getMonth() + 1)}-${pad(date.getDate())}`
}

/** 周期起始日（含今日共 days 天） */
const windowStart = computed(() => {
  const end = new Date()
  const start = new Date(end.getFullYear(), end.getMonth(), end.getDate())
  start.setDate(start.getDate() - (days.value - 1))
  return dateKey(start)
})

/** runs 为「最近 200 条」，再按所选周期过滤（ISO 前 10 位即本地日期） */
const runsInWindow = computed(() =>
  runs.value.filter((run) => run.start_time.slice(0, 10) >= windowStart.value),
)

/* ---------------- 汇总指标 ---------------- */

const totalRuns = computed(() => daily.value.reduce((sum, item) => sum + item.total, 0))

const totalSucceeded = computed(() =>
  daily.value.reduce((sum, item) => sum + item.succeeded, 0),
)

const totalFailed = computed(() => daily.value.reduce((sum, item) => sum + item.failed, 0))

/** 周期内跳过数（老后端 daily 无 skipped 字段时回退 0） */
const totalSkipped = computed(() =>
  daily.value.reduce((sum, item) => sum + (item.skipped ?? 0), 0),
)

const successRate = computed(() => {
  // 分母排除 skipped：跳过是主动放弃，不算失败，计入会把成功率往 0 拉
  const finished = totalRuns.value - totalSkipped.value
  if (finished <= 0) return '—'
  return `${Math.round((totalSucceeded.value / finished) * 100)}`
})

const durations = computed(() =>
  runsInWindow.value
    .map((run) => run.duration)
    .filter((value): value is number => typeof value === 'number'),
)

const avgDuration = computed(() => {
  if (!durations.value.length) return '—'
  const avg = durations.value.reduce((sum, value) => sum + value, 0) / durations.value.length
  return formatDuration(avg)
})

const maxRun = computed(() => {
  let best: PipelineRunStat | null = null
  for (const run of runsInWindow.value) {
    if (typeof run.duration === 'number' && (!best || (best.duration ?? 0) < run.duration)) {
      best = run
    }
  }
  return best
})

const hasData = computed(() => daily.value.length > 0 || runs.value.length > 0)

/* ---------------- 热力图选日 → 当日明细 ---------------- */

const selectedDate = ref<string | null>(null)

function onHeatmapSelect(date: string): void {
  selectedDate.value = selectedDate.value === date ? null : date
}

const dayRuns = computed(() =>
  selectedDate.value
    ? runsInWindow.value.filter((run) => run.start_time.slice(0, 10) === selectedDate.value)
    : [],
)
</script>

<template>
  <div>
    <!-- 返回链接 -->
    <RouterLink class="back" :to="`/pipelines/${pipelineId}`">
      <svg viewBox="0 0 16 16" fill="none" aria-hidden="true">
        <path
          d="M10 3 L5 8 L10 13"
          stroke="currentColor"
          stroke-width="1.6"
          stroke-linecap="round"
          stroke-linejoin="round"
        />
      </svg>
      {{ t('stats.backToDetail') }}
    </RouterLink>

    <PageHeader
      :title="t('stats.titleWithName', { name: pipeline?.name ?? pipelineId })"
      :subtitle="pipeline?.description ?? t('stats.defaultSubtitle', { id: pipelineId })"
    >
      <template #actions>
        <code class="pid-chip">{{ pipelineId }}</code>
        <div class="segmented" role="tablist" :aria-label="t('stats.periodLabel')">
          <button
            v-for="option in DAYS_OPTIONS"
            :key="option"
            type="button"
            class="segmented__item"
            :class="{ 'segmented__item--active': days === option }"
            role="tab"
            :aria-selected="days === option"
            @click="days = option"
          >
            {{ t('stats.daysOption', { n: option }) }}
          </button>
        </div>
      </template>
    </PageHeader>

    <!-- 加载 / 错误 -->
    <div v-if="statsLoading && !hasData" class="page-loading">
      <Spinner :size="16" /> {{ t('stats.loadingStats') }}
    </div>
    <Card v-else-if="loadError" :padded="false">
      <Empty :title="t('stats.loadFailed')" :description="loadError">
        <Btn size="sm" @click="loadStats">{{ t('common.retry') }}</Btn>
      </Empty>
    </Card>

    <template v-else>
      <!-- ======== 汇总指标 ======== -->
      <section class="metrics-grid">
        <StatCard
          :index="0"
          :label="t('stats.totalRuns')"
          :value="formatNumber(totalRuns)"
          tone="accent"
          :trend="t('stats.lastNDays', { n: days })"
        />
        <StatCard
          :index="1"
          :label="t('stats.successRate')"
          :value="successRate"
          :unit="successRate === '—' ? '' : '%'"
          tone="success"
          :trend="t('common.trendOkFail', { ok: formatNumber(totalSucceeded), failed: formatNumber(totalFailed) })"
        />
        <StatCard
          :index="2"
          :label="t('stats.avgDuration')"
          :value="avgDuration"
          tone="info"
          :trend="t('stats.trendAvg', { n: runsInWindow.length })"
        />
        <StatCard
          :index="3"
          :label="t('stats.maxDuration')"
          :value="maxRun ? formatDuration(maxRun.duration) : '—'"
          tone="warning"
          :trend="maxRun ? `Run #${maxRun.id}` : undefined"
        />
      </section>

      <!-- 空数据 -->
      <Card v-if="!hasData" :padded="false">
        <Empty
          :title="t('stats.emptyTitle')"
          :description="t('stats.emptyDesc', { name: pipeline?.name ?? pipelineId, days })"
        />
      </Card>

      <template v-else>
        <!-- ======== 趋势 + 分布 ======== -->
        <section class="charts-grid">
          <Card
            :title="t('stats.durationTrendTitle')"
            :subtitle="t('stats.durationTrendSubtitle')"
            :padded="false"
          >
            <div class="chart-wrap">
              <DurationTrendChart :runs="runsInWindow" />
            </div>
          </Card>
          <Card :title="t('stats.statusDistTitle')" :subtitle="t('stats.statusDistSubtitle')" :padded="false">
            <div class="chart-wrap">
              <StatusDonut :runs="runsInWindow" />
            </div>
          </Card>
        </section>

        <!-- ======== 日历热力图 + 当日明细 ======== -->
        <Card
          :title="t('stats.calendarTitle')"
          :subtitle="t('stats.calendarSubtitle')"
          :padded="true"
          class="heatmap-card"
        >
          <CalendarHeatmap
            :daily="daily"
            :days="days"
            :selected="selectedDate"
            @select="onHeatmapSelect"
          />
          <DayRunsList v-if="selectedDate" :date="selectedDate" :runs="dayRuns" />
        </Card>
      </template>
    </template>
  </div>
</template>

<style scoped>
.back {
  display: inline-flex;
  align-items: center;
  gap: 6px;
  margin-bottom: 12px;
  font-size: 12.5px;
  color: var(--text-muted);
  transition: color var(--transition-fast);
}

.back:hover {
  color: var(--accent);
}

.back svg {
  width: 13px;
  height: 13px;
}

.pid-chip {
  font-size: 12px;
  color: var(--info);
  background: var(--info-soft);
  border: 1px solid rgba(56, 209, 230, 0.25);
  border-radius: var(--radius-pill);
  padding: 3px 10px;
}

/* 周期 segmented control */
.segmented {
  display: inline-flex;
  padding: 3px;
  border: 1px solid var(--border-strong);
  border-radius: var(--radius-md);
  background: var(--surface-2);
  gap: 2px;
}

.segmented__item {
  padding: 4px 14px;
  border: none;
  border-radius: var(--radius-sm);
  background: transparent;
  font-family: var(--font-display);
  font-size: 12.5px;
  letter-spacing: 0.02em;
  color: var(--text-muted);
  cursor: pointer;
  transition:
    background var(--transition-fast),
    color var(--transition-fast),
    box-shadow var(--transition-fast);
}

.segmented__item:hover {
  color: var(--text);
}

.segmented__item--active {
  color: var(--accent-contrast);
  background: var(--accent);
  box-shadow: var(--shadow-glow);
}

/* page-loading 在 styles/shared.css */

.metrics-grid {
  display: grid;
  grid-template-columns: repeat(auto-fit, minmax(210px, 1fr));
  gap: 16px;
  margin-bottom: 16px;
}

.charts-grid {
  display: grid;
  grid-template-columns: minmax(0, 1.9fr) minmax(320px, 1fr);
  gap: 16px;
  margin-bottom: 16px;
  align-items: start;
}

@media (max-width: 900px) {
  .charts-grid {
    grid-template-columns: 1fr;
  }
}

.chart-wrap {
  padding: 14px 16px 10px;
}

.heatmap-card {
  margin-bottom: 0;
}
</style>
