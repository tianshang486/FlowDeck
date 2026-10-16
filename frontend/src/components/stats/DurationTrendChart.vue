<script setup lang="ts">
/* ============================================================
   DurationTrendChart：时长趋势图（ECharts 折线 + 分色散点）
   取舍：主线（细中性灰线）按时序连接全部有耗时的点，呈现整体
   耗时走势；成功/失败以散点覆盖分色（绿=成功 / 红=失败），
   状态一眼可辨；running/pending 无 duration 不参与绘图。
   ============================================================ */
import { computed, onBeforeUnmount, onMounted, ref, watch } from 'vue'
import { useI18n } from 'vue-i18n'
import type { PipelineRunStat } from '../../api/types'
import { useThemeStore } from '../../stores/theme'
import { formatDateTime, formatDuration } from '../../composables/format'
import { cssVar, echarts, type ChartOption } from './chart'

const { t } = useI18n()

const props = defineProps<{
  runs: PipelineRunStat[]
}>()

const themeStore = useThemeStore()
const container = ref<HTMLDivElement | null>(null)

let chart: echarts.ECharts | null = null
let observer: ResizeObserver | null = null

/** 有耗时的点按开始时间升序 */
const points = computed(() =>
  props.runs
    .filter((run) => typeof run.duration === 'number')
    .slice()
    .sort((a, b) => a.start_time.localeCompare(b.start_time)),
)

const hasData = computed(() => points.value.length > 0)

interface TooltipParam {
  marker: string
  seriesName: string
  value: [string | number, number]
}

function fmtTime(value: string | number): string {
  const iso = typeof value === 'number' ? new Date(value).toISOString() : value
  return formatDateTime(iso)
}

function buildOption(): ChartOption {
  const mono = cssVar('--font-mono')
  return {
    animationDuration: 360,
    grid: { left: 46, right: 16, top: 32, bottom: 28 },
    legend: {
      top: 0,
      right: 0,
      icon: 'circle',
      itemWidth: 9,
      itemHeight: 9,
      itemGap: 14,
      textStyle: { color: cssVar('--text-muted'), fontSize: 11 },
    },
    tooltip: {
      trigger: 'item',
      backgroundColor: cssVar('--surface'),
      borderColor: cssVar('--border-strong'),
      padding: [8, 12],
      textStyle: { color: cssVar('--text'), fontSize: 12, fontFamily: mono },
      formatter: (params) => {
        const p = (Array.isArray(params) ? params[0] : params) as unknown as TooltipParam
        return [
          `${p.marker}${p.seriesName}`,
          `<span style="font-family:${mono}">${fmtTime(p.value[0])}</span>`,
          `耗时 <b style="font-family:${mono}">${formatDuration(p.value[1])}</b>`,
        ].join('<br/>')
      },
    },
    xAxis: {
      type: 'time',
      axisLine: { lineStyle: { color: cssVar('--border-strong') } },
      axisTick: { show: false },
      axisLabel: {
        color: cssVar('--text-muted'),
        fontSize: 11,
        fontFamily: mono,
        hideOverlap: true,
      },
      splitLine: { show: false },
    },
    yAxis: {
      type: 'value',
      name: '秒',
      nameGap: 14,
      nameTextStyle: { color: cssVar('--text-faint'), fontSize: 11 },
      axisLabel: {
        color: cssVar('--text-muted'),
        fontSize: 11,
        fontFamily: mono,
      },
      splitLine: {
        lineStyle: { color: cssVar('--border'), type: 'dashed' },
      },
    },
    series: [
      {
        name: '耗时走势',
        type: 'line',
        silent: true,
        showSymbol: false,
        z: 1,
        lineStyle: {
          color: cssVar('--text-faint'),
          width: 1.4,
          opacity: 0.65,
        },
        data: points.value.map((run) => [run.start_time, run.duration as number]),
      },
      {
        name: '成功',
        type: 'scatter',
        symbolSize: 6,
        z: 3,
        itemStyle: { color: cssVar('--success') },
        data: points.value
          .filter((run) => run.status === 'succeeded')
          .map((run) => [run.start_time, run.duration as number]),
      },
      {
        name: '失败',
        type: 'scatter',
        symbolSize: 8.5,
        z: 4,
        itemStyle: {
          color: cssVar('--danger'),
          borderColor: cssVar('--surface'),
          borderWidth: 1,
        },
        data: points.value
          .filter((run) => run.status === 'failed')
          .map((run) => [run.start_time, run.duration as number]),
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
    // 容器由 v-if 渲染，等待 DOM 就绪后再建图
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
  <div class="trend">
    <div v-show="hasData" ref="container" class="trend__canvas" />
    <div v-if="!hasData" class="trend__empty">{{ t('stats.trendEmpty') }}</div>
  </div>
</template>

<style scoped>
.trend__canvas {
  width: 100%;
  height: 280px;
}

.trend__empty {
  display: flex;
  align-items: center;
  justify-content: center;
  height: 280px;
  font-size: 13px;
  color: var(--text-faint);
}
</style>
