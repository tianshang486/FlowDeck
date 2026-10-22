<script setup lang="ts">
/* Naive UI DatePicker 封装：对外暴露与原生 input 相同的字符串 v-model
   （YYYY-MM-DD / YYYY-MM-DD HH:mm），调用方无需感知 naive 的时间戳模型；
   主题与语言由 App.vue 的全局 NConfigProvider 注入（composables/naiveTheme）。 */
import { computed } from 'vue'
import { NDatePicker } from 'naive-ui'

const props = withDefaults(
  defineProps<{
    modelValue: string | null
    /** date = 日期（YYYY-MM-DD）；datetime = 日期+分钟（YYYY-MM-DD HH:mm）；
        daterange = 日期区间（"YYYY-MM-DD ~ YYYY-MM-DD"） */
    type?: 'date' | 'datetime' | 'daterange'
    placeholder?: string
    disabled?: boolean
    /** 日期粒度禁用（时间戳为当日零点），透传 NDatePicker is-date-disabled */
    isDateDisabled?: (ts: number) => boolean
  }>(),
  {
    type: 'date',
    placeholder: undefined,
    disabled: false,
  },
)

const emit = defineEmits<{ 'update:modelValue': [value: string | null] }>()

const valueFormat = computed(() =>
  props.type === 'datetime' ? 'yyyy-MM-dd HH:mm' : 'yyyy-MM-dd',
)

/* daterange：对外仍是字符串 v-model（"起 ~ 止"），内部转 naive 的二元数组 */
const rangeValue = computed<[string, string] | null>(() => {
  if (props.type !== 'daterange' || !props.modelValue) return null
  const parts = props.modelValue.split('~').map((s) => s.trim())
  return parts.length === 2 ? (parts as [string, string]) : null
})

function onRangeUpdate(value: [string, string] | null): void {
  emit('update:modelValue', value ? `${value[0]} ~ ${value[1]}` : null)
}
</script>

<template>
  <NDatePicker
    v-if="props.type === 'daterange'"
    :formatted-value="rangeValue"
    :value-format="valueFormat"
    type="daterange"
    :placeholder="props.placeholder"
    :disabled="props.disabled"
    :is-date-disabled="props.isDateDisabled"
    :clearable="false"
    update-value-on-close
    @update:formatted-value="onRangeUpdate"
  />
  <NDatePicker
    v-else
    :formatted-value="props.modelValue"
    :value-format="valueFormat"
    :type="props.type"
    :placeholder="props.placeholder"
    :disabled="props.disabled"
    :is-date-disabled="props.isDateDisabled"
    :clearable="false"
    update-value-on-close
    @update:formatted-value="emit('update:modelValue', $event)"
  />
</template>
