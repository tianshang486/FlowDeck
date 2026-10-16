<script setup lang="ts">
/* 语法高亮 pretty JSON 渲染块（任务输出 / 输入参数共用） */
import { computed } from 'vue'

const props = withDefaults(
  defineProps<{
    value: unknown
    maxHeight?: string
    emptyText?: string
  }>(),
  {
    maxHeight: undefined,
    emptyText: 'null',
  },
)

function escapeHtml(text: string): string {
  return text.replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;')
}

const TOKEN_RE =
  /("(?:\\.|[^"\\])*")(\s*:)?|\b(true|false|null)\b|(-?\d+(?:\.\d+)?(?:[eE][+-]?\d+)?)/g

const rendered = computed<string>(() => {
  if (props.value === null || props.value === undefined) {
    return `<span class="pj-null">${escapeHtml(props.emptyText)}</span>`
  }
  let json: string
  try {
    json = JSON.stringify(props.value, null, 2)
  } catch {
    return `<span class="pj-str">${escapeHtml(String(props.value))}</span>`
  }
  if (json === undefined) {
    return `<span class="pj-null">${escapeHtml(props.emptyText)}</span>`
  }
  return escapeHtml(json).replace(
    TOKEN_RE,
    (match: string, str: string | undefined, colon: string | undefined, keyword: string | undefined): string => {
      if (str !== undefined) {
        return colon !== undefined
          ? `<span class="pj-key">${str}</span>${colon}`
          : `<span class="pj-str">${str}</span>`
      }
      if (keyword !== undefined) {
        return `<span class="pj-kw">${keyword}</span>`
      }
      return `<span class="pj-num">${match}</span>`
    },
  )
})
</script>

<template>
  <pre
    class="pj"
    :style="props.maxHeight ? { maxHeight: props.maxHeight } : undefined"
  ><code v-html="rendered" /></pre>
</template>

<style scoped>
.pj {
  margin: 0;
  background: var(--bg-soft);
  border: 1px solid var(--border);
  border-radius: var(--radius-md);
  padding: 12px 14px;
  overflow: auto;
  line-height: 1.6;
  font-family: var(--font-mono);
  font-size: 12.5px;
  transition: border-color var(--transition-fast);
}

.pj:hover {
  border-color: var(--border-strong);
}

.pj :deep(.pj-key) {
  color: var(--info);
}

.pj :deep(.pj-str) {
  color: var(--success);
}

.pj :deep(.pj-num) {
  color: var(--accent);
  font-variant-numeric: tabular-nums;
}

.pj :deep(.pj-kw) {
  color: var(--pending);
}

.pj :deep(.pj-null) {
  color: var(--text-faint);
}
</style>
