/* ============================================================
   vue-i18n 实例：默认中文（zh-CN），可切英文（en）。
   - 持久化到 localStorage（key: flowdeck-locale）；
   - 非组件上下文（如 format.ts）可直接 import i18n 用 global.t。
   ============================================================ */
import { createI18n } from 'vue-i18n'
import zhCN from './zh-CN'
import en from './en'

export type Locale = 'zh-CN' | 'en'

export const LOCALE_KEY = 'flowdeck-locale'

function readStoredLocale(): Locale {
  try {
    const stored = localStorage.getItem(LOCALE_KEY)
    if (stored === 'en' || stored === 'zh-CN') return stored
  } catch {
    /* localStorage 不可用时走默认 */
  }
  return 'zh-CN'
}

const i18n = createI18n({
  legacy: false,
  locale: readStoredLocale(),
  fallbackLocale: 'zh-CN',
  messages: { 'zh-CN': zhCN, en },
})

/** 切换语言并持久化（设置页语言卡片调用） */
export function setLocale(locale: Locale): void {
  ;(i18n.global.locale as unknown as { value: Locale }).value = locale
  try {
    localStorage.setItem(LOCALE_KEY, locale)
  } catch {
    /* 忽略持久化失败 */
  }
  document.documentElement.lang = locale
}

export function currentLocale(): Locale {
  return (i18n.global.locale as unknown as { value: Locale }).value
}

export default i18n
