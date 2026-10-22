<script setup lang="ts">
/* ============================================================
   TaskTypeMenu：「新建任务」下拉菜单（数据库 / HTTP / Python 三类）
   - 数据库任务走 720px 弹窗（弹窗内可切换 SQL 脚本 / 存储过程两种执行方式）；
     HTTP / Python 跳转全屏编辑页
   ============================================================ */
import { onBeforeUnmount, ref } from 'vue'
import { useI18n } from 'vue-i18n'
import type { UiTaskType } from '../../api/types'

const emit = defineEmits<{ select: [type: UiTaskType] }>()

const { t } = useI18n()

const open = ref(false)
const root = ref<HTMLElement | null>(null)

const ITEMS: { type: UiTaskType; label: string }[] = [
  { type: 'sql', label: 'uitasks.newDatabase' },
  { type: 'http', label: 'uitasks.newHttp' },
  { type: 'python', label: 'uitasks.newPython' },
]

function toggle(): void {
  open.value = !open.value
  if (open.value) document.addEventListener('mousedown', onDocMousedown)
}

function close(): void {
  open.value = false
  document.removeEventListener('mousedown', onDocMousedown)
}

function onDocMousedown(event: MouseEvent): void {
  if (root.value && !root.value.contains(event.target as Node)) close()
}

function choose(type: UiTaskType): void {
  close()
  emit('select', type)
}

onBeforeUnmount(() => document.removeEventListener('mousedown', onDocMousedown))
</script>

<template>
  <div ref="root" class="menu">
    <button type="button" class="btn btn--primary btn--sm menu__trigger" @click="toggle">
      {{ t('uitasks.createTask') }}
      <svg class="menu__caret" viewBox="0 0 10 6" fill="none" aria-hidden="true">
        <path d="M1 1 L5 5 L9 1" stroke="currentColor" stroke-width="1.5" stroke-linecap="round" />
      </svg>
    </button>

    <div v-if="open" class="menu__panel">
      <button
        v-for="item in ITEMS"
        :key="item.type"
        type="button"
        class="menu__item"
        @click="choose(item.type)"
      >
        {{ t(item.label) }}
      </button>
    </div>
  </div>
</template>

<style scoped>
.menu {
  position: relative;
  display: inline-flex;
}

.menu__trigger {
  display: inline-flex;
  align-items: center;
  gap: 6px;
  padding: 4px 11px;
  border: 1px solid transparent;
  border-radius: var(--radius-sm);
  background: var(--accent);
  color: var(--accent-contrast);
  font-family: var(--font-display);
  font-size: 12px;
  font-weight: 500;
  cursor: pointer;
  transition: var(--transition-fast);
}

.menu__trigger:hover {
  background: var(--accent-strong);
  box-shadow: var(--shadow-glow);
}

.menu__caret {
  width: 10px;
  height: 6px;
}

.menu__panel {
  position: absolute;
  top: calc(100% + 6px);
  right: 0;
  z-index: var(--z-topbar);
  min-width: 168px;
  padding: 5px;
  display: flex;
  flex-direction: column;
  gap: 2px;
  background: var(--surface);
  border: 1px solid var(--card-border);
  border-radius: var(--radius-md);
  box-shadow: var(--shadow-2), var(--card-inset);
}

.menu__item {
  padding: 7px 10px;
  border: none;
  border-radius: var(--radius-sm);
  background: none;
  color: var(--text);
  font-size: 12.5px;
  text-align: left;
  cursor: pointer;
  transition: var(--transition-fast);
}

.menu__item:hover {
  background: var(--surface-2);
  color: var(--text-strong);
}
</style>
