<script setup lang="ts">
/* ============================================================
   JsonChecksEditor：HTTP 响应 JSON 断言编辑器
   - 每行：启用 / 点路径（$ 开头）/ 判定运算符 / 期望值 / 删除
   - op=exists 时无需期望值（输入框禁用）
   ============================================================ */
import { computed } from 'vue'
import { useI18n } from 'vue-i18n'
import { NSelect } from 'naive-ui'
import Btn from '../Btn.vue'
import type { JsonCheck, JsonCheckOp } from '../../api/types'

const props = defineProps<{ checks: JsonCheck[] }>()

const { t } = useI18n()

const OPS: JsonCheckOp[] = ['exists', 'equals', 'not_equals', 'contains', 'regex', 'gt', 'lt']

function opLabel(op: JsonCheckOp): string {
  const map: Record<JsonCheckOp, string> = {
    exists: t('taskEditor.opExists'),
    equals: t('taskEditor.opEquals'),
    not_equals: t('taskEditor.opNotEquals'),
    contains: t('taskEditor.opContains'),
    regex: t('taskEditor.opRegex'),
    gt: t('taskEditor.opGt'),
    lt: t('taskEditor.opLt'),
  }
  return map[op]
}

function needsValue(op: JsonCheckOp): boolean {
  return op !== 'exists'
}

function addRow(): void {
  props.checks.push({ path: '$', op: 'equals', value: '', enabled: true })
}

function removeRow(index: number): void {
  props.checks.splice(index, 1)
}

// computed：切换界面语言后运算符下拉文案实时更新
const OP_OPTIONS = computed(() => OPS.map((op) => ({ label: opLabel(op), value: op })))
</script>

<template>
  <div class="checks">
    <div
      v-for="(check, index) in checks"
      :key="index"
      class="checks__row"
      :class="{ 'checks__row--off': !check.enabled }"
    >
      <label class="checks__on">
        <input v-model="check.enabled" type="checkbox" />
      </label>
      <input
        v-model="check.path"
        class="fd-input fd-input--mono checks__input"
        type="text"
        placeholder="$.code"
        :title="t('taskEditor.httpCheckPathHint')"
      />
      <NSelect
        :value="check.op"
        :options="OP_OPTIONS"
        class="checks__op"
        @update:value="(v) => (check.op = v as JsonCheckOp)"
      />
      <input
        v-model="check.value"
        class="fd-input fd-input--mono checks__input"
        type="text"
        :disabled="!needsValue(check.op)"
        placeholder="0"
      />
      <Btn size="sm" variant="danger" @click="removeRow(index)">×</Btn>
    </div>

    <div v-if="!checks.length" class="checks__empty">{{ t('taskEditor.kvEmpty') }}</div>

    <div>
      <Btn size="sm" @click="addRow">{{ t('taskEditor.httpAddCheck') }}</Btn>
    </div>
  </div>
</template>

<style scoped>
.checks {
  display: flex;
  flex-direction: column;
  gap: 6px;
}

.checks__row {
  display: grid;
  grid-template-columns: 34px minmax(0, 1.2fr) 120px minmax(0, 1fr) 34px;
  gap: 6px;
  align-items: center;
}

.checks__on {
  display: flex;
  align-items: center;
  justify-content: center;
}

.checks__on input {
  accent-color: var(--accent);
  cursor: pointer;
}

.checks__input,
.checks__op {
  width: 100%;
  font-size: 12px;
  min-width: 0;
}

.checks__row--off .checks__input,
.checks__row--off .checks__op {
  opacity: 0.5;
}

.checks__empty {
  font-size: 11.5px;
  color: var(--text-faint);
}
</style>
