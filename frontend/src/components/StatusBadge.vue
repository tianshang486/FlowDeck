<script setup lang="ts">
import { computed } from 'vue'
import { statusText } from '../composables/format'

const props = defineProps<{
  status: string
  /** 仅显示圆点（表格紧凑场景） */
  dotOnly?: boolean
}>()

const label = computed(() => statusText(props.status))
</script>

<template>
  <span
    class="status-badge"
    :class="[`status-badge--${props.status}`]"
    :data-status="props.status"
    :title="label"
  >
    <span class="status-badge__dot" />
    <span v-if="!props.dotOnly" class="status-badge__label">{{ label }}</span>
  </span>
</template>

<style scoped>
.status-badge {
  display: inline-flex;
  align-items: center;
  gap: 6px;
  padding: 2px 10px 2px 8px;
  border-radius: var(--radius-pill);
  font-size: 12px;
  line-height: 1.6;
  white-space: nowrap;
  border: 1px solid transparent;
}

.status-badge__dot {
  flex: none;
  width: 7px;
  height: 7px;
  border-radius: 50%;
  background: currentColor;
}

.status-badge__label {
  font-weight: 500;
}

/* 成功 = 翠绿 */
.status-badge--succeeded {
  color: var(--success);
  background: var(--success-soft);
  border-color: rgba(52, 211, 153, 0.25);
}

/* 失败 = 绯红 */
.status-badge--failed {
  color: var(--danger);
  background: var(--danger-soft);
  border-color: rgba(240, 85, 77, 0.25);
}

/* 运行中 = 琥珀 + 呼吸脉冲 */
.status-badge--running {
  color: var(--warning);
  background: var(--warning-soft);
  border-color: rgba(245, 165, 36, 0.3);
}

.status-badge--running .status-badge__dot {
  animation: fd-pulse 1.6s ease-out infinite;
}

/* 等待 = 暗淡 */
.status-badge--pending {
  color: var(--pending);
  background: var(--pending-soft);
  border-color: rgba(125, 135, 152, 0.22);
}

/* 已跳过 = 石板灰 */
.status-badge--skipped {
  color: var(--skipped);
  background: var(--skipped-soft);
  border-color: rgba(107, 120, 137, 0.22);
}

[data-theme='light'] .status-badge--succeeded {
  border-color: rgba(14, 159, 110, 0.25);
}

[data-theme='light'] .status-badge--failed {
  border-color: rgba(212, 60, 52, 0.22);
}

[data-theme='light'] .status-badge--running {
  border-color: rgba(192, 122, 0, 0.28);
}
</style>
