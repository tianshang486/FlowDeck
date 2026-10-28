<script setup lang="ts">
/* ============================================================
   CalendarHeatmap：GitHub 贡献图风格日历热力图（纯 CSS grid）
   - 列 = 周（周一起始），行 = 星期一~日
   - 0 次 = 深底色；运行越多越亮琥珀（按周期内最大值分 4 档）
   - hover title 显示当日运行数 / 成功率；点击 emit select(date)
   ============================================================ */
import { computed } from 'vue'
import { useI18n } from 'vue-i18n'
import type { PipelineDailyStat } from '../../api/types'
import { cssVar } from './chart'

const props = withDefaults(
  defineProps<{
    daily: PipelineDailyStat[]
    days: number
    selected?: string | null
  }>(),
  {
    selected: null,
  },
)

const emit = defineEmits<{
  select: [date: string]
}>()

const { t, locale } = useI18n()

interface Cell {
  date: string
  total: number
  succeeded: number
  failed: number
  skipped: number
  level: number
  inRange: boolean
}

const pad = (n: number) => String(n).padStart(2, '0')

function dateKey(date: Date): string {
  return `${date.getFullYear()}-${pad(date.getMonth() + 1)}-${pad(date.getDate())}`
}

/** 周数组（每项 7 个 cell），网格 flow: column */
const weeks = computed<Cell[][]>(() => {
  const byDate = new Map(props.daily.map((item) => [item.date, item]))
  const maxTotal = Math.max(1, ...props.daily.map((item) => item.total))

  const today = new Date()
  const end = new Date(today.getFullYear(), today.getMonth(), today.getDate())
  const start = new Date(end)
  start.setDate(end.getDate() - (props.days - 1))

  // 对齐到周一
  const gridStart = new Date(start)
  gridStart.setDate(gridStart.getDate() - (gridStart.getDay() + 6) % 7)

  const cells: Cell[] = []
  for (const cursor = new Date(gridStart); cursor <= end; cursor.setDate(cursor.getDate() + 1)) {
    const key = dateKey(cursor)
    const stat = byDate.get(key)
    const total = stat?.total ?? 0
    const level =
      total === 0 ? 0 : Math.min(4, Math.max(1, Math.ceil((total / maxTotal) * 4)))
    cells.push({
      date: key,
      total,
      succeeded: stat?.succeeded ?? 0,
      failed: stat?.failed ?? 0,
      skipped: stat?.skipped ?? 0,
      level,
      inRange: key >= dateKey(start),
    })
  }

  const groups: Cell[][] = []
  for (let i = 0; i < cells.length; i += 7) groups.push(cells.slice(i, i + 7))
  return groups
})

/** 星期标尺（周一起始；zh 显示单字 / en 显示单字母，随语言切换） */
const WEEKDAY_LABELS = computed(() => {
  const fmt = new Intl.DateTimeFormat(locale.value === 'zh-CN' ? 'zh-CN' : 'en-US', {
    weekday: 'narrow',
  })
  // 2024-01-01 是周一
  return Array.from({ length: 7 }, (_, i) => fmt.format(new Date(2024, 0, 1 + i)))
})

/** 每列（周）的月份标签：与上一周月份不同才显示 */
const monthLabels = computed(() => {
  const fmt = new Intl.DateTimeFormat(locale.value === 'zh-CN' ? 'zh-CN' : 'en-US', {
    month: 'short',
  })
  return weeks.value.map((week) => {
    const first = week.find((cell) => cell.inRange) ?? week[0]
    if (!first) return ''
    const month = Number(first.date.slice(5, 7))
    return month % 3 === 1 ? fmt.format(new Date(2024, month - 1, 1)) : ''
  })
})

/** 琥珀 → 指定透明度的 rgba（token 为 hex 时精确换算） */
function amber(alpha: number): string {
  const hex = cssVar('--accent')
  const match = /^#?([0-9a-f]{6})$/i.exec(hex)
  if (!match) return `color-mix(in srgb, var(--accent) ${Math.round(alpha * 100)}%, transparent)`
  const value = Number.parseInt(match[1], 16)
  return `rgba(${(value >> 16) & 255}, ${(value >> 8) & 255}, ${value & 255}, ${alpha})`
}

const LEVEL_ALPHA = [0, 0.22, 0.42, 0.66, 1]

function cellStyle(cell: Cell): Record<string, string> {
  if (!cell.inRange) return { visibility: 'hidden' }
  if (cell.level === 0) return { background: 'var(--surface-3)' }
  return { background: amber(LEVEL_ALPHA[cell.level]) }
}

function cellTitle(cell: Cell): string {
  if (cell.total === 0) return t('stats.noRunsOn', { date: cell.date })
  // 成功率分母排除 skipped：跳过不算失败
  const finished = Math.max(0, cell.total - (cell.skipped ?? 0))
  const rate = finished > 0 ? Math.round((cell.succeeded / finished) * 100) : 0
  return t('stats.cellTitle', { date: cell.date, total: cell.total, rate, failed: cell.failed })
}

function onSelect(cell: Cell): void {
  if (!cell.inRange) return
  emit('select', cell.date)
}
</script>

<template>
  <div class="hm">
    <div class="hm__scroll">
      <div class="hm__inner">
        <!-- 月份标尺 -->
        <div class="hm__months">
          <span class="hm__corner" />
          <span v-for="(label, i) in monthLabels" :key="i" class="hm__month">
            {{ label }}
          </span>
        </div>

        <div class="hm__body">
          <!-- 星期标尺 -->
          <div class="hm__weekdays">
            <span v-for="(label, i) in WEEKDAY_LABELS" :key="i" class="hm__weekday">
              {{ i % 2 === 0 ? label : '' }}
            </span>
          </div>

          <!-- 热力格（列 = 周） -->
          <div class="hm__grid">
            <template v-for="(week, wi) in weeks" :key="wi">
              <button
                v-for="cell in week"
                :key="cell.date"
                type="button"
                class="hm__cell"
                :class="{ 'hm__cell--selected': cell.date === props.selected }"
                :style="cellStyle(cell)"
                :title="cellTitle(cell)"
                :aria-label="cellTitle(cell)"
                @click="onSelect(cell)"
              />
            </template>
          </div>
        </div>
      </div>
    </div>

    <!-- 图例 -->
    <div class="hm__legend">
      <span class="hm__legend-text">{{ t('stats.legendLess') }}</span>
      <span class="hm__legend-cell" style="background: var(--surface-3)" />
      <span
        v-for="level in 4"
        :key="level"
        class="hm__legend-cell"
        :style="{ background: amber(LEVEL_ALPHA[level]) }"
      />
      <span class="hm__legend-text">{{ t('stats.legendMore') }}</span>
      <span v-if="props.selected" class="hm__legend-hint">{{ t('stats.legendHint') }}</span>
    </div>
  </div>
</template>

<style scoped>
.hm__scroll {
  overflow-x: auto;
  padding-bottom: 4px;
}

.hm__inner {
  display: inline-flex;
  flex-direction: column;
  gap: 4px;
  min-width: 100%;
}

.hm__months {
  display: flex;
  gap: 3px;
  margin-left: 24px; /* 与星期标尺同宽 */
}

.hm__corner {
  flex: none;
  width: 0;
}

.hm__month {
  width: 13px;
  flex: none;
  font-size: 10px;
  line-height: 1.6;
  color: var(--text-faint);
  white-space: nowrap;
  overflow: visible;
}

.hm__body {
  display: flex;
  gap: 6px;
}

.hm__weekdays {
  display: grid;
  grid-template-rows: repeat(7, 13px);
  gap: 3px;
  flex: none;
  padding-top: 0;
}

.hm__weekday {
  font-size: 9.5px;
  line-height: 13px;
  color: var(--text-faint);
  text-align: right;
  width: 18px;
}

.hm__grid {
  display: grid;
  grid-auto-flow: column;
  grid-template-rows: repeat(7, 13px);
  grid-auto-columns: 13px;
  gap: 3px;
}

.hm__cell {
  width: 13px;
  height: 13px;
  padding: 0;
  border: 1px solid transparent;
  border-radius: 3px;
  cursor: pointer;
  transition:
    transform var(--transition-fast),
    box-shadow var(--transition-fast);
}

.hm__cell:hover {
  transform: scale(1.25);
  box-shadow: 0 0 6px rgba(245, 165, 36, 0.4);
}

.hm__cell--selected {
  border-color: var(--accent);
  box-shadow:
    0 0 0 2px var(--accent-soft),
    0 0 8px rgba(245, 165, 36, 0.5);
}

.hm__legend {
  display: flex;
  align-items: center;
  gap: 4px;
  margin-top: 12px;
  justify-content: flex-end;
}

.hm__legend-text {
  font-size: 11px;
  color: var(--text-faint);
  margin: 0 3px;
}

.hm__legend-cell {
  width: 11px;
  height: 11px;
  border-radius: 3px;
}

.hm__legend-hint {
  margin-left: 12px;
  font-size: 11px;
  color: var(--accent);
}
</style>
