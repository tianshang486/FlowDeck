import { defineStore } from 'pinia'

/**
 * 全局应用状态：加载计数（顶栏细进度条）等。
 * Toast 状态见 components/Toast.ts（模块级轻实现）。
 */
export const useAppStore = defineStore('app', {
  state: () => ({
    /** 进行中的加载请求数（>0 时顶栏显示琥珀进度条） */
    loadingCount: 0,
  }),

  getters: {
    loading: (state) => state.loadingCount > 0,
  },

  actions: {
    begin() {
      this.loadingCount++
    },

    end() {
      if (this.loadingCount > 0) this.loadingCount--
    },
  },
})
