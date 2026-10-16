<script setup lang="ts">
/* ============================================================
   ToggleSwitch：通知规则启用开关（v-model）
   样式语系对齐 pipeline/ParamsForm 的 pf-switch
   ============================================================ */
defineProps<{
  modelValue: boolean
  disabled?: boolean
}>()

const emit = defineEmits<{
  'update:modelValue': [value: boolean]
}>()
</script>

<template>
  <button
    type="button"
    class="switch"
    role="switch"
    :aria-checked="modelValue"
    :disabled="disabled"
    @click="emit('update:modelValue', !modelValue)"
  >
    <span class="switch__knob" />
  </button>
</template>

<style scoped>
.switch {
  position: relative;
  flex: none;
  width: 38px;
  height: 20px;
  padding: 0;
  border-radius: var(--radius-pill);
  border: 1px solid var(--border-strong);
  background: var(--surface-3);
  cursor: pointer;
  transition:
    background var(--transition-fast),
    border-color var(--transition-fast),
    box-shadow var(--transition-fast);
}

.switch:disabled {
  opacity: 0.45;
  cursor: not-allowed;
}

.switch__knob {
  position: absolute;
  top: 2px;
  left: 2px;
  width: 14px;
  height: 14px;
  border-radius: 50%;
  background: var(--text-faint);
  transition:
    transform var(--transition-base),
    background var(--transition-fast);
}

.switch[aria-checked='true'] {
  background: var(--accent-soft);
  border-color: var(--accent-line);
}

.switch[aria-checked='true'] .switch__knob {
  transform: translateX(18px);
  background: var(--accent);
  box-shadow: 0 0 8px rgba(245, 165, 36, 0.55);
}

.switch:not(:disabled):focus-visible {
  outline: none;
  box-shadow: var(--shadow-focus);
}
</style>
