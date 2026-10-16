import { defineStore } from 'pinia'

export type Theme = 'dark' | 'light'

const STORAGE_KEY = 'flowdeck-theme'

function readStoredTheme(): Theme {
  try {
    const stored = localStorage.getItem(STORAGE_KEY)
    if (stored === 'dark' || stored === 'light') return stored
  } catch {
    /* localStorage 不可用时走默认 */
  }
  return 'dark'
}

/**
 * 主题仓库：默认暗色「控制室」模式，可切换浅色「工作日」模式。
 * 持久化到 localStorage，并在 <html data-theme> 上生效。
 */
export const useThemeStore = defineStore('theme', {
  state: () => ({
    theme: readStoredTheme() as Theme,
  }),

  getters: {
    isDark: (state) => state.theme === 'dark',
  },

  actions: {
    /** 应用当前主题到 DOM（main.ts 在挂载前调用，防闪白） */
    init() {
      this.apply()
    },

    set(theme: Theme) {
      this.theme = theme
      this.apply()
    },

    toggle() {
      this.set(this.theme === 'dark' ? 'light' : 'dark')
    },

    apply() {
      document.documentElement.dataset.theme = this.theme
      try {
        localStorage.setItem(STORAGE_KEY, this.theme)
      } catch {
        /* 忽略持久化失败 */
      }
    },
  },
})
