<script setup lang="ts">
/* ============================================================
   TagRadioGroup：radio 标签组（fd-tag 视觉的标签式单选）
   收编各处重复的 .type-checks/.type-check 模板与样式：
   任务类型 / 调度方式 / 认证方式 / 请求体模式 …
   ============================================================ */
export interface TagRadioOption {
  value: string
  label: string
  /** fd-tag 色系，缺省 neutral */
  tone?: 'neutral' | 'info' | 'warning' | 'success' | 'danger'
}

defineProps<{
  modelValue: string
  options: TagRadioOption[]
  disabled?: boolean
}>()

const emit = defineEmits<{ 'update:modelValue': [value: string] }>()
</script>

<template>
  <div class="trg">
    <label
      v-for="opt in options"
      :key="opt.value"
      class="trg__item"
      :class="{ 'trg__item--checked': modelValue === opt.value }"
    >
      <input
        type="radio"
        :value="opt.value"
        :checked="modelValue === opt.value"
        :disabled="disabled"
        @change="emit('update:modelValue', opt.value)"
      />
      <span class="fd-tag" :class="`fd-tag--${opt.tone ?? 'neutral'}`">{{ opt.label }}</span>
    </label>
  </div>
</template>

<style scoped>
.trg {
  display: flex;
  gap: 8px;
  flex-wrap: wrap;
}

.trg__item {
  display: flex;
  align-items: center;
  cursor: pointer;
  padding: 4px 8px;
  border: 1px solid transparent;
  border-radius: var(--radius-sm);
  transition: var(--transition-fast);
}

.trg__item input {
  accent-color: var(--accent);
}

.trg__item--checked {
  border-color: var(--accent-line);
  background: var(--accent-soft);
}
</style>
