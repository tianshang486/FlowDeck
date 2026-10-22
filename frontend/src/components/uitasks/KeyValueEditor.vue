<script setup lang="ts">
/* ============================================================
   KeyValueEditor：键值对编辑器（query / headers / form / multipart 共用）
   - 每行：启用开关 / 键 / 值 / 密钥标记（脱敏）/ 删除
   - 直接就地修改传入的 items 数组（父组件持有同一引用）
   ============================================================ */
import { useI18n } from 'vue-i18n'
import Btn from '../Btn.vue'
import type { HttpKVItem } from '../../api/types'

const props = withDefaults(
  defineProps<{
    items: HttpKVItem[]
    /** 是否显示「密钥」列（form/multipart 也保留，便于脱敏） */
    showSecret?: boolean
  }>(),
  { showSecret: true },
)

const { t } = useI18n()

function addRow(): void {
  props.items.push({ key: '', value: '', enabled: true, secret: false })
}

function removeRow(index: number): void {
  props.items.splice(index, 1)
}
</script>

<template>
  <div class="kv">
    <div v-if="items.length" class="kv__head" :class="{ 'kv__head--no-secret': !props.showSecret }">
      <span class="kv__col kv__col--on">{{ t('taskEditor.kvEnabled') }}</span>
      <span class="kv__col">{{ t('taskEditor.kvKey') }}</span>
      <span class="kv__col kv__col--value">{{ t('taskEditor.kvValue') }}</span>
      <span v-if="props.showSecret" class="kv__col kv__col--secret">{{ t('taskEditor.kvSecret') }}</span>
      <span class="kv__col kv__col--act"></span>
    </div>

    <div
      v-for="(item, index) in items"
      :key="index"
      class="kv__row"
      :class="{ 'kv__row--no-secret': !props.showSecret, 'kv__row--off': !item.enabled }"
    >
      <label class="kv__on">
        <input v-model="item.enabled" type="checkbox" />
      </label>
      <input v-model="item.key" class="fd-input fd-input--mono kv__input" type="text" placeholder="key" />
      <input
        v-model="item.value"
        class="fd-input fd-input--mono kv__input kv__col--value"
        type="text"
        placeholder="value"
      />
      <label v-if="props.showSecret" class="kv__secret" :title="t('taskEditor.kvSecret')">
        <input v-model="item.secret" type="checkbox" />
      </label>
      <Btn size="sm" variant="danger" @click="removeRow(index)">×</Btn>
    </div>

    <div v-if="!items.length" class="kv__empty">{{ t('taskEditor.kvEmpty') }}</div>

    <div>
      <Btn size="sm" @click="addRow">{{ t('taskEditor.kvAdd') }}</Btn>
    </div>
  </div>
</template>

<style scoped>
.kv {
  display: flex;
  flex-direction: column;
  gap: 6px;
}

.kv__head,
.kv__row {
  display: grid;
  grid-template-columns: 34px minmax(0, 1fr) minmax(0, 1.6fr) 46px 34px;
  gap: 6px;
  align-items: center;
}

.kv__head--no-secret,
.kv__row--no-secret {
  grid-template-columns: 34px minmax(0, 1fr) minmax(0, 1.6fr) 34px;
}

.kv__col {
  font-size: 11px;
  color: var(--text-faint);
}

.kv__col--on,
.kv__col--secret,
.kv__col--act {
  text-align: center;
}

.kv__on,
.kv__secret {
  display: flex;
  align-items: center;
  justify-content: center;
}

.kv__on input,
.kv__secret input {
  accent-color: var(--accent);
  cursor: pointer;
}

.kv__input {
  width: 100%;
  font-size: 12px;
  min-width: 0;
}

.kv__row--off .kv__input {
  opacity: 0.5;
}

.kv__empty {
  font-size: 11.5px;
  color: var(--text-faint);
}
</style>
