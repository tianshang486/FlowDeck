<script lang="ts">
/* 模块级弹窗栈：多弹窗叠加时（如管理列表上再开编辑框），ESC 只关最上层，
   body 滚动锁也等全部关闭才释放 */
const modalStack: symbol[] = []
</script>

<script setup lang="ts">
import { watch, onBeforeUnmount } from 'vue'
import { useI18n } from 'vue-i18n'

const { t } = useI18n()

const props = withDefaults(
  defineProps<{
    open: boolean
    title?: string
    width?: string
    /** 点击遮罩是否关闭 */
    closeOnOverlay?: boolean
  }>(),
  {
    title: undefined,
    width: '520px',
    closeOnOverlay: true,
  },
)

const emit = defineEmits<{
  close: []
}>()

const modalId = Symbol('fd-modal')

/** 按下是否落在遮罩自身：仅当按下与抬起都在遮罩上才视为点击遮罩 */
let overlayPressed = false

/**
 * 不能只用 mousedown.self 关闭：Windows Chrome 下原生 select 弹层收起时，
 * 会向弹层关闭后光标所在元素派发游离 mousedown，若该位置是遮罩会误关弹窗。
 * 同时要求抬起也在遮罩上，可避免“面板内按下拖到遮罩上松开”的误关。
 */
function onOverlayMousedown(event: MouseEvent) {
  overlayPressed = event.target === event.currentTarget
}

function onOverlayMouseup(event: MouseEvent) {
  if (overlayPressed && event.target === event.currentTarget && props.closeOnOverlay) emit('close')
  overlayPressed = false
}

function onKeydown(event: KeyboardEvent) {
  if (event.key === 'Escape' && props.open && modalStack[modalStack.length - 1] === modalId) {
    emit('close')
  }
}

/** 从弹窗栈移除并解绑事件；栈空时才释放 body 滚动锁 */
function detach(): void {
  const index = modalStack.indexOf(modalId)
  if (index !== -1) modalStack.splice(index, 1)
  document.removeEventListener('keydown', onKeydown)
  if (!modalStack.length) document.body.style.overflow = ''
}

watch(
  () => props.open,
  (open) => {
    if (open) {
      overlayPressed = false
      modalStack.push(modalId)
      document.addEventListener('keydown', onKeydown)
      document.body.style.overflow = 'hidden'
    } else {
      detach()
    }
  },
)

onBeforeUnmount(detach)
</script>

<template>
  <Teleport to="body">
    <Transition name="fd-modal">
      <div
        v-if="props.open"
        class="modal-overlay"
        @mousedown="onOverlayMousedown"
        @mouseup="onOverlayMouseup"
      >
        <div class="modal-panel" role="dialog" aria-modal="true" :style="{ maxWidth: props.width }">
          <header class="modal-panel__header">
            <h3 class="modal-panel__title">{{ props.title }}</h3>
            <button class="modal-panel__close" :aria-label="t('common.close')" @click="emit('close')">
              <svg width="14" height="14" viewBox="0 0 14 14" fill="none">
                <path
                  d="M2 2 L12 12 M12 2 L2 12"
                  stroke="currentColor"
                  stroke-width="1.6"
                  stroke-linecap="round"
                />
              </svg>
            </button>
          </header>
          <div class="modal-panel__body">
            <slot />
          </div>
          <footer v-if="$slots.footer" class="modal-panel__footer">
            <slot name="footer" />
          </footer>
        </div>
      </div>
    </Transition>
  </Teleport>
</template>

<style scoped>
.modal-overlay {
  position: fixed;
  inset: 0;
  z-index: var(--z-modal);
  display: flex;
  align-items: flex-start;
  justify-content: center;
  padding: 12vh 20px 40px;
  background: var(--overlay);
  backdrop-filter: blur(3px);
  -webkit-backdrop-filter: blur(3px);
}

.modal-panel {
  width: 100%;
  max-height: 76vh;
  display: flex;
  flex-direction: column;
  background: var(--surface);
  border: 1px solid var(--card-border);
  border-radius: var(--radius-lg);
  box-shadow: var(--shadow-2), var(--card-inset);
  overflow: hidden;
}

.modal-panel__header {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 12px;
  padding: 16px 20px;
  border-bottom: 1px solid var(--border);
}

.modal-panel__title {
  font-size: 15px;
  letter-spacing: 0.02em;
}

.modal-panel__close {
  display: flex;
  align-items: center;
  justify-content: center;
  width: 26px;
  height: 26px;
  border: none;
  border-radius: var(--radius-xs);
  background: none;
  color: var(--text-faint);
  cursor: pointer;
  transition: var(--transition-fast);
}

.modal-panel__close:hover {
  color: var(--text);
  background: var(--surface-2);
}

.modal-panel__body {
  padding: 20px;
  overflow: auto;
}

.modal-panel__footer {
  display: flex;
  justify-content: flex-end;
  gap: 10px;
  padding: 14px 20px;
  border-top: 1px solid var(--border);
}

/* 过渡 */
.fd-modal-enter-active,
.fd-modal-leave-active {
  transition: opacity 200ms var(--ease-out);
}

.fd-modal-enter-active .modal-panel,
.fd-modal-leave-active .modal-panel {
  transition: transform 240ms var(--ease-out);
}

.fd-modal-enter-from,
.fd-modal-leave-to {
  opacity: 0;
}

.fd-modal-enter-from .modal-panel {
  transform: translateY(14px) scale(0.985);
}

.fd-modal-leave-to .modal-panel {
  transform: translateY(8px) scale(0.99);
}
</style>
