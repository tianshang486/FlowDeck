<script setup lang="ts">
/* ============================================================
   PythonTaskForm：Python 脚本编辑
   - CodeArea（等宽 + Tab 缩进）；无沙箱声明如实展示
   ============================================================ */
import { useI18n } from 'vue-i18n'
import CodeArea from './CodeArea.vue'

const script = defineModel<string>({ default: '' })

const { t } = useI18n()
</script>

<template>
  <div class="py">
    <div class="py__field">
      <span class="form__label">{{ t('taskEditor.pyScript') }} <span class="form__star">*</span></span>
      <CodeArea v-model="script" :rows="22" :placeholder="t('taskEditor.pyPlaceholder')" />
      <span class="form__hint">{{ t('taskEditor.pyScriptHint') }}</span>
      <span class="form__hint">{{ t('taskEditor.pyResultHint') }}</span>
    </div>

    <p class="py__warn">{{ t('taskEditor.pySandboxWarn') }}</p>
  </div>
</template>

<style scoped>
.py {
  display: flex;
  flex-direction: column;
  gap: 12px;
}

.py__field {
  display: flex;
  flex-direction: column;
  gap: 6px;
}

.form__label {
  font-size: 12px;
  letter-spacing: 0.04em;
  color: var(--text-muted);
}

.form__star {
  color: var(--danger);
}

.form__hint {
  font-size: 11px;
  color: var(--text-faint);
  line-height: 1.5;
}

.py__warn {
  margin: 0;
  padding: 10px 12px;
  border: 1px solid var(--warning-soft);
  border-left: 3px solid var(--warning);
  border-radius: var(--radius-sm);
  background: var(--warning-soft);
  color: var(--text);
  font-size: 11.5px;
  line-height: 1.6;
}
</style>
