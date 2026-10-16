/* ============================================================
   Toast 轻实现：composable + 渲染宿主（无第三方依赖）
   用法：const toast = useToast(); toast.success('已保存')
   宿主：<ToastHost /> 挂在 App.vue 根部（全局样式见 base.css）
   ============================================================ */

import { defineComponent, h, reactive, TransitionGroup } from 'vue'
import i18n from '../i18n'

export type ToastType = 'success' | 'error' | 'info' | 'warning'

export interface ToastItem {
  id: number
  type: ToastType
  message: string
}

const DEFAULT_DURATION = 3200

let nextId = 1
/** 模块级响应式队列（不经 pinia，保持零依赖轻量） */
const toasts = reactive<ToastItem[]>([])

function push(type: ToastType, message: string, duration = DEFAULT_DURATION): void {
  const item: ToastItem = { id: nextId++, type, message }
  toasts.push(item)
  if (toasts.length > 6) toasts.shift()
  window.setTimeout(() => dismiss(item.id), duration)
}

function dismiss(id: number): void {
  const index = toasts.findIndex((item) => item.id === id)
  if (index !== -1) toasts.splice(index, 1)
}

export function useToast() {
  return {
    success: (message: string, duration?: number) => push('success', message, duration),
    error: (message: string, duration?: number) => push('error', message, duration),
    info: (message: string, duration?: number) => push('info', message, duration),
    warning: (message: string, duration?: number) => push('warning', message, duration),
    dismiss,
  }
}

/** 全局唯一挂载一次；样式类 .fd-toast* 定义在 styles/base.css */
export const ToastHost = defineComponent({
  name: 'ToastHost',
  setup() {
    return () =>
      h(
        TransitionGroup,
        { name: 'fd-toast', tag: 'div', class: 'fd-toasts' },
        {
          default: () =>
            toasts.map((item) =>
              h(
                'div',
                {
                  key: item.id,
                  class: ['fd-toast', `fd-toast--${item.type}`],
                  role: 'status',
                },
                [
                  h('span', { class: 'fd-toast__dot' }),
                  h('span', { class: 'fd-toast__msg' }, item.message),
                  h(
                    'button',
                    {
                      class: 'fd-toast__close',
                      'aria-label': i18n.global.t('common.close'),
                      onClick: () => dismiss(item.id),
                    },
                    '×',
                  ),
                ],
              ),
            ),
        },
      )
  },
})
