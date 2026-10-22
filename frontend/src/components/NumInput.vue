<script setup lang="ts">
/* ============================================================
   NumInput：数字输入统一封装（NInputNumber，全局主题来自 App.vue）
   - width 100%，带原生步进按钮（数字组件形态，区别于文本框）
   - 清空时若传 fallback 则落位 fallback（非空 number 字段防 null 越界）
   ============================================================ */
import { computed } from 'vue'
import { NInputNumber } from 'naive-ui'

const props = withDefaults(
  defineProps<{
    modelValue: number | null
    min?: number
    max?: number
    step?: number
    placeholder?: string
    disabled?: boolean
    /** 清空时的落位值（不给则回 null） */
    fallback?: number
  }>(),
  {
    min: undefined,
    max: undefined,
    step: undefined,
    placeholder: undefined,
    disabled: false,
    fallback: undefined,
  },
)

const emit = defineEmits<{ 'update:modelValue': [value: number | null] }>()

const value = computed<number | null>(() => props.modelValue)

function onUpdate(v: number | null): void {
  emit('update:modelValue', v ?? props.fallback ?? null)
}
</script>

<template>
  <NInputNumber
    :value="value"
    :min="props.min"
    :max="props.max"
    :step="props.step"
    :placeholder="props.placeholder"
    :disabled="props.disabled"
    class="num-input"
    @update:value="onUpdate"
  />
</template>

<style scoped>
.num-input {
  width: 100%;
}
</style>
