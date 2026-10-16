<script setup lang="ts">
import { useI18n } from 'vue-i18n'

const { t } = useI18n()
const props = withDefaults(
  defineProps<{
    size?: number
    /** 线宽 */
    stroke?: number
  }>(),
  {
    size: 16,
    stroke: 2,
  },
)
</script>

<template>
  <svg
    class="spinner"
    :width="props.size"
    :height="props.size"
    viewBox="0 0 24 24"
    fill="none"
    role="img"
    :aria-label="t('common.loading')"
  >
    <circle
      class="spinner__track"
      cx="12"
      cy="12"
      r="9"
      :stroke-width="props.stroke"
      stroke="currentColor"
      opacity="0.18"
    />
    <circle
      class="spinner__arc"
      cx="12"
      cy="12"
      r="9"
      :stroke-width="props.stroke"
      stroke="currentColor"
      stroke-linecap="round"
      stroke-dasharray="42 15"
    />
  </svg>
</template>

<style scoped>
.spinner {
  display: inline-block;
  animation: fd-spin 0.9s linear infinite;
}

.spinner__track,
.spinner__arc {
  fill: none;
}
</style>
