/* ============================================================
   naive-ui 全局主题：App.vue 挂一次 NConfigProvider，全站共用
   - 色值与 styles/tokens.css 两套主题同步（琥珀主色 / 明暗双主题）
   - 界面语言与 i18n locale 联动
   之后任何组件直接使用 N 系组件即可，无需再包局部 provider
   ============================================================ */
import { computed, type ComputedRef } from 'vue'
import { darkTheme, zhCN, dateZhCN, enUS, dateEnUS } from 'naive-ui'
import type { GlobalThemeOverrides } from 'naive-ui'
import { useI18n } from 'vue-i18n'
import { useThemeStore } from '../stores/theme'

/* 主题覆写：色值与 styles/tokens.css 两套主题同步 */
const darkOverrides: GlobalThemeOverrides = {
  common: {
    /* 字体与全站 --font-body 对齐，避免 Naive 默认 v-sans（Segoe UI）混入 */
    fontFamily:
      "'Microsoft YaHei UI', 'PingFang SC', 'Noto Sans SC', 'Segoe UI', system-ui, sans-serif",
    /* 中等尺寸控件高度对齐 .fd-input（36px），保证 NSelect/NInputNumber/
       NDatePicker 与原生输入框同排不参差 */
    heightMedium: '36px',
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
    heightMedium: '36px',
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

export interface NaiveTheme {
  theme: ComputedRef<typeof darkTheme | undefined>
  themeOverrides: ComputedRef<GlobalThemeOverrides>
  locale: ComputedRef<typeof zhCN | typeof enUS>
  dateLocale: ComputedRef<typeof dateZhCN | typeof dateEnUS>
}

export function useNaiveTheme(): NaiveTheme {
  const themeStore = useThemeStore()
  const { locale } = useI18n()
  const localeZh = computed(() => locale.value.startsWith('zh'))
  return {
    theme: computed(() => (themeStore.isDark ? darkTheme : undefined)),
    themeOverrides: computed(() => (themeStore.isDark ? darkOverrides : lightOverrides)),
    locale: computed(() => (localeZh.value ? zhCN : enUS)),
    dateLocale: computed(() => (localeZh.value ? dateZhCN : dateEnUS)),
  }
}
