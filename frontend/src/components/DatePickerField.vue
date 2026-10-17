<script setup lang="ts">
/* Naive UI DatePicker 封装：统一注入 FlowDeck 主题（暗/浅）与界面语言，
   对外暴露与原生 input 相同的字符串 v-model（YYYY-MM-DD / YYYY-MM-DD HH:mm），
   调用方无需感知 naive-ui 的时间戳模型与主题配置。 */
import { computed } from 'vue'
import {
  NConfigProvider,
  NDatePicker,
  darkTheme,
  zhCN,
  dateZhCN,
  enUS,
  dateEnUS,
} from 'naive-ui'
import type { GlobalThemeOverrides } from 'naive-ui'
import { useI18n } from 'vue-i18n'
import { useThemeStore } from '../stores/theme'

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

const themeStore = useThemeStore()
const { locale } = useI18n()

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

const isDark = computed(() => themeStore.isDark)
const localeZh = computed(() => locale.value.startsWith('zh'))

/* 主题覆写：色值与 styles/tokens.css 两套主题同步 */
const darkOverrides: GlobalThemeOverrides = {
  common: {
    /* 字体与全站 --font-body 对齐，避免 Naive 默认 v-sans（Segoe UI）混入 */
    fontFamily:
      "'Microsoft YaHei UI', 'PingFang SC', 'Noto Sans SC', 'Segoe UI', system-ui, sans-serif",
    primaryColor: '#f5a524',
    primaryColorHover: '#ffc24d',
    primaryColorPressed: '#ffc24d',
    primaryColorSuppl: '#ffc24d',
    popoverColor: '#16202e',
    inputColor: 'rgba(139, 150, 168, 0.08)',
    actionColor: '#1c2838',
    borderColor: 'rgba(139, 150, 168, 0.3)',
    dividerColor: 'rgba(139, 150, 168, 0.16)',
    textColorBase: '#e8eef7',
    textColor1: '#ffffff',
    textColor2: '#e8eef7',
    textColor3: '#8b96a8',
    borderRadius: '6px',
  },
}

const lightOverrides: GlobalThemeOverrides = {
  common: {
    fontFamily:
      "'Microsoft YaHei UI', 'PingFang SC', 'Noto Sans SC', 'Segoe UI', system-ui, sans-serif",
    primaryColor: '#d98a06',
    primaryColorHover: '#b36d00',
    primaryColorPressed: '#b36d00',
    primaryColorSuppl: '#b36d00',
    popoverColor: '#fffdf8',
    borderColor: 'rgba(35, 42, 54, 0.24)',
    dividerColor: 'rgba(35, 42, 54, 0.12)',
    borderRadius: '6px',
  },
}
</script>

<template>
  <NConfigProvider
    :theme="isDark ? darkTheme : undefined"
    :theme-overrides="isDark ? darkOverrides : lightOverrides"
    :locale="localeZh ? zhCN : enUS"
    :date-locale="localeZh ? dateZhCN : dateEnUS"
    abstract
  >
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
  </NConfigProvider>
</template>
