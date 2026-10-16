<script setup lang="ts">
import { computed } from 'vue'

const props = withDefaults(
  defineProps<{
    /** 指标标签 */
    label: string
    /** 主数值（大字 Chakra Petch） */
    value: string | number
    /** 数值单位 */
    unit?: string
    /** 色调 */
    tone?: 'accent' | 'success' | 'danger' | 'info' | 'warning' | 'neutral'
    /** 趋势位文字（如 "+12%" / "较昨日"） */
    trend?: string
    /** 趋势方向 */
    trendDir?: 'up' | 'down' | 'flat'
    /** staggered 揭示序号（0 起） */
    index?: number
    /** 数值加载中（骨架 shimmer） */
    loading?: boolean
  }>(),
  {
    unit: undefined,
    tone: 'neutral',
    trend: undefined,
    trendDir: 'flat',
    index: 0,
    loading: false,
  },
)

const trendArrow = computed(() => {
  if (props.trendDir === 'up') return '▲'
  if (props.trendDir === 'down') return '▼'
  return ''
})
</script>

<template>
  <div
    class="stat reveal"
    :class="`stat--${props.tone}`"
    :style="{ '--fd-i': props.index }"
  >
    <!-- 精密仪表角标刻度 -->
    <span class="stat__tick stat__tick--tl" aria-hidden="true" />
    <span class="stat__tick stat__tick--br" aria-hidden="true" />

    <p class="stat__label">{{ props.label }}</p>

    <div class="stat__value-row">
      <span v-if="props.loading" class="stat__value stat__value--skeleton">&nbsp;&nbsp;&nbsp;&nbsp;</span>
      <span v-else class="stat__value">{{ props.value }}</span>
      <span v-if="props.unit && !props.loading" class="stat__unit">{{ props.unit }}</span>
    </div>

    <div v-if="props.trend || $slots.footer" class="stat__footer">
      <span
        v-if="props.trend"
        class="stat__trend"
        :class="[`stat__trend--${props.trendDir}`, { 'stat__trend--live': props.tone === 'warning' }]"
      >
        <span v-if="trendArrow" class="stat__trend-arrow">{{ trendArrow }}</span>
        {{ props.trend }}
      </span>
      <slot name="footer" />
    </div>
  </div>
</template>

<style scoped>
.stat {
  position: relative;
  padding: 18px 20px 16px;
  background: var(--surface);
  border: 1px solid var(--card-border);
  border-radius: var(--radius-md);
  box-shadow: var(--shadow-1), var(--card-inset);
  overflow: hidden;
  transition:
    border-color var(--transition-fast),
    transform var(--transition-base),
    box-shadow var(--transition-base);
}

.stat:hover {
  transform: translateY(-2px);
  border-color: var(--stat-hover-border, var(--border-strong));
}

/* 色调变量（作用在 .stat--x 上） */
.stat--accent {
  --stat-accent: var(--accent);
  --stat-hover-border: var(--accent-line);
}

.stat--success {
  --stat-accent: var(--success);
  --stat-hover-border: rgba(52, 211, 153, 0.35);
}

.stat--danger {
  --stat-accent: var(--danger);
  --stat-hover-border: rgba(240, 85, 77, 0.35);
}

.stat--info {
  --stat-accent: var(--info);
  --stat-hover-border: rgba(56, 209, 230, 0.35);
}

.stat--warning {
  --stat-accent: var(--warning);
  --stat-hover-border: rgba(245, 165, 36, 0.4);
}

.stat--neutral {
  --stat-accent: var(--text-muted);
  --stat-hover-border: var(--border-strong);
}

/* 角标刻度：L 形精密边角 */
.stat__tick {
  position: absolute;
  width: 12px;
  height: 12px;
  border-color: var(--stat-accent, var(--accent));
  opacity: 0.55;
  transition: opacity var(--transition-fast);
}

.stat:hover .stat__tick {
  opacity: 1;
}

.stat__tick--tl {
  top: 6px;
  left: 6px;
  border-top: 1.5px solid;
  border-left: 1.5px solid;
  border-top-left-radius: 4px;
}

.stat__tick--br {
  bottom: 6px;
  right: 6px;
  border-bottom: 1.5px solid;
  border-right: 1.5px solid;
  border-bottom-right-radius: 4px;
}

.stat__label {
  font-size: 12px;
  letter-spacing: 0.08em;
  color: var(--text-muted);
}

.stat__value-row {
  display: flex;
  align-items: baseline;
  gap: 6px;
  margin-top: 8px;
}

.stat__value {
  font-family: var(--font-display);
  font-weight: 600;
  font-size: 32px;
  line-height: 1.05;
  letter-spacing: 0.01em;
  color: var(--stat-accent, var(--text-strong));
  font-variant-numeric: tabular-nums;
}

.stat--neutral .stat__value {
  color: var(--text-strong);
}

.stat__value--skeleton {
  border-radius: var(--radius-xs);
  background: linear-gradient(100deg, var(--surface-2) 40%, var(--surface-3) 50%, var(--surface-2) 60%);
  background-size: 200% 100%;
  animation: stat-shimmer 1.4s ease-in-out infinite;
}

.stat__unit {
  font-size: 13px;
  color: var(--text-muted);
}

.stat__footer {
  display: flex;
  align-items: center;
  gap: 8px;
  margin-top: 10px;
  min-height: 20px;
}

.stat__trend {
  display: inline-flex;
  align-items: center;
  gap: 4px;
  font-size: 12px;
  color: var(--text-muted);
  font-family: var(--font-mono);
}

.stat__trend--up {
  color: var(--success);
}

.stat__trend--down {
  color: var(--danger);
}

/* 运行中：琥珀脉冲 */
.stat__trend--live {
  color: var(--warning);
}

.stat__trend--live::before {
  content: '';
  width: 7px;
  height: 7px;
  border-radius: 50%;
  background: var(--warning);
  animation: fd-pulse 1.6s ease-out infinite;
}

@keyframes stat-shimmer {
  to {
    background-position: -200% 0;
  }
}
</style>
