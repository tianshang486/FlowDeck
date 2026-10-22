<script setup lang="ts">
/* ============================================================
   CodeArea：等宽文本域（Tab 键插入两个空格）
   - 刻意不做语法高亮、不引 Monaco/CodeMirror（体积与维护成本）
   ============================================================ */
withDefaults(
  defineProps<{
    rows?: number
    placeholder?: string
    /** 用后即弃的单行样式（如 JSON 体小输入） */
    resize?: boolean
  }>(),
  { rows: 14, placeholder: '', resize: true },
)

const model = defineModel<string>({ default: '' })

/** Tab：不移动焦点，插入两个空格（保持贴脚本的编辑手感） */
function onKeydown(event: KeyboardEvent): void {
  if (event.key !== 'Tab') return
  event.preventDefault()
  const target = event.target as HTMLTextAreaElement
  const start = target.selectionStart
  const end = target.selectionEnd
  const insert = '  '
  model.value = model.value.slice(0, start) + insert + model.value.slice(end)
  const caret = start + insert.length
  requestAnimationFrame(() => target.setSelectionRange(caret, caret))
}
</script>

<template>
  <textarea
    v-model="model"
    class="code-area"
    :class="{ 'code-area--fixed': !resize }"
    :rows="rows"
    :placeholder="placeholder"
    spellcheck="false"
    autocomplete="off"
    @keydown="onKeydown"
  />
</template>

<style scoped>
.code-area {
  width: 100%;
  padding: 10px 12px;
  border: 1px solid var(--border-strong);
  border-radius: var(--radius-sm);
  background: var(--surface-2);
  color: var(--text);
  font-family: var(--font-mono);
  font-size: 12.5px;
  line-height: 1.6;
  resize: vertical;
  tab-size: 2;
}

.code-area:focus {
  outline: none;
  border-color: var(--accent-line);
  box-shadow: var(--shadow-focus);
}

.code-area::placeholder {
  color: var(--text-faint);
}

.code-area--fixed {
  resize: none;
}
</style>
