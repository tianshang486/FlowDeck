<script setup lang="ts">
/* ============================================================
   StatusDonut：状态分布环形图（ECharts pie）
   状态色对齐 tokens：成功绿 / 失败红 / 运行中琥珀 / 已跳过灰 / 等待灰
   ============================================================ */
import { computed, onBeforeUnmount, onMounted, ref, watch } from 'vue'
import { useI18n } from 'vue-i18n'
import type { PipelineRunStat, RunStatus } from '../../api/types'
import { statusText } from '../../composables/format'
import { useThemeStore } from '../../stores/theme'
import { cssVar, echarts, type ChartOption } from './chart'

const { t } = useI18n()

const props = defineProps<{
  runs: PipelineRunStat[]
}>()

const themeStore = useThemeStore()
const container = ref<HTMLDivElement | null>(null)

let chart: echarts.ECharts | null = null
let observer: ResizeObserver | null = null

interface SliceDef {
  status: RunStatus
  colorVar: string
}

const SLICES: SliceDef[] = [
  { status: 'succeeded', colorVar: '--success' },
  { status: 'failed', colorVar: '--danger' },
  { status: 'running', colorVar: '--warning' },
  { status: 'skipped', colorVar: '--skipped' },
  { status: 'pending', colorVar: '--pending' },
]

const counts = computed(() => {
  const map = new Map<RunStatus, number>()
  for (const run of props.runs) {
    map.set(run.status, (map.get(run.status) ?? 0) + 1)
  }
  return map
})

const total = computed(() => props.runs.length)
const hasData = computed(() => total.value > 0)

function buildOption(): ChartOption {
  const mono = cssVar('--font-mono')
  const display = cssVar('--font-display')
  return {
    animationDuration: 360,
    title: {
      text: String(total.value),
      subtext: t('stats.donutTotalRuns'),
      left: 'center',
      top: '37%',
      itemGap: 4,
      textStyle: {
        color: cssVar('--text-strong'),
        fontSize: 26,
        fontFamily: display,
        fontWeight: 600,
      },
      subtextStyle: {
        color: cssVar('--text-muted'),
        fontSize: 11,
      },
    },
    legend: {
      bottom: 0,
      icon: 'circle',
      itemWidth: 9,
      itemHeight: 9,
      itemGap: 12,
      textStyle: { color: cssVar('--text-muted'), fontSize: 11 },
    },
    tooltip: {
      trigger: 'item',
      backgroundColor: cssVar('--surface'),
      borderColor: cssVar('--border-strong'),
      padding: [8, 12],
      textStyle: { color: cssVar('--text'), fontSize: 12, fontFamily: mono },
      formatter: t('stats.donutTooltip'),
    },
    series: [
      {
        type: 'pie',
        radius: ['52%', '74%'],
        center: ['50%', '44%'],
        avoidLabelOverlap: true,
        itemStyle: {
          borderColor: cssVar('--surface'),
          borderWidth: 2,
        },
        label: {
          color: cssVar('--text-muted'),
          fontSize: 11,
          formatter: '{b} {d}%',
        },
        labelLine: {
          length: 10,
          length2: 8,
          lineStyle: { color: cssVar('--border-strong') },
        },
        emphasis: {
          scale: true,
          scaleSize: 4,
        },
        data: SLICES.filter((slice) => (counts.value.get(slice.status) ?? 0) > 0).map(
          (slice) => ({
            name: statusText(slice.status),
            value: counts.value.get(slice.status) ?? 0,
            itemStyle: { color: cssVar(slice.colorVar) },
          }),
        ),
      },
    ],
  }
}

function render(): void {
  if (!container.value) return
  if (!chart) {
    chart = echarts.init(container.value)
    observer = new ResizeObserver(() => chart?.resize())
    observer.observe(container.value)
  }
  chart.setOption(buildOption(), { notMerge: true })
}

watch(
  () => props.runs,
  () => render(),
)
watch(
  () => themeStore.theme,
  () => render(),
)
watch(hasData, async (ok) => {
  if (ok) {
    await Promise.resolve()
    render()
  }
})

onMounted(() => {
  if (hasData.value) render()
})

onBeforeUnmount(() => {
  observer?.disconnect()
  observer = null
  chart?.dispose()
  chart = null
})
</script>

<template>
  <div class="donut">
    <div v-show="hasData" ref="container" class="donut__canvas" />
    <div v-if="!hasData" class="donut__empty">{{ t('stats.donutEmpty') }}</div>
  </div>
</template>

<style scoped>
.donut__canvas {
  width: 100%;
  height: 280px;
}

.donut__empty {
  display: flex;
  align-items: center;
  justify-content: center;
  height: 280px;
  font-size: 13px;
  color: var(--text-faint);
}
</style>
