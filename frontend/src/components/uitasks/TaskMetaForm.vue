<script setup lang="ts">
/* ============================================================
   TaskMetaForm：任务元信息 + 动态参数 + 调度 + 超时/重试/启用
   故意与旧 SQL 弹窗各写一份（约 50 行重复），避免改动既有弹窗的风险
   - 直接就地修改父组件传入的 meta reactive 对象
   - 「从任务主体提取参数」（按用声明）：父组件传入 extractPayload，
     本组件调 /params/extract 拿建议，diff 后由用户确认合并（建议非事实源）
   ============================================================ */
import { ref } from 'vue'
import { useI18n } from 'vue-i18n'
import Btn from '../Btn.vue'
import ToggleSwitch from '../notifications/ToggleSwitch.vue'
import SchedulingFields from '../SchedulingFields.vue'
import { extractUiParams } from '../../api/client'
import type { ExtractedParam } from '../../api/types'
import type { EditorMetaState, ExtractPayload } from './types'

const props = defineProps<{
  meta: EditorMetaState
  /** 编辑既有任务：id 只读 */
  editing: boolean
  /** 提供即显示「提取参数」按钮；null = 当前主体为空 */
  extractPayload: ExtractPayload | null
}>()

const { t } = useI18n()

function addParamDef(): void {
  props.meta.paramDefs.push({ name: '', default: '', required: false, description: '' })
}

function removeParamDef(index: number): void {
  props.meta.paramDefs.splice(index, 1)
}

/* ---------------- 按用声明：提取参数建议 ---------------- */

type Suggestion = ExtractedParam & { checked: boolean }

const extracting = ref(false)
const extracted = ref(false)
const suggestions = ref<Suggestion[]>([])
const unresolved = ref<string[]>([])
const reassigned = ref(false)
const syntaxError = ref<string | null>(null)

async function extract(): Promise<void> {
  if (!props.extractPayload || extracting.value) return
  extracting.value = true
  syntaxError.value = null
  reassigned.value = false
  unresolved.value = []
  suggestions.value = []
  try {
    const result = await extractUiParams(props.extractPayload)
    if (!result.syntax_ok) {
      syntaxError.value = result.syntax_error ?? ''
    } else {
      // 已声明的名字仍显示但默认不勾选，勾选态由用户决定
      const declared = new Set(props.meta.paramDefs.map((d) => d.name))
      suggestions.value = result.params.map((p) => ({ ...p, checked: !declared.has(p.name) }))
      unresolved.value = result.unresolved
      reassigned.value = result.reassigned
    }
    extracted.value = true
  } finally {
    extracting.value = false
  }
}

/** 勾选的建议合并进参数表（跳过空名与重名；line 仅用于展示，不入库） */
function addSelected(): void {
  const declared = new Set(props.meta.paramDefs.map((d) => d.name))
  for (const s of suggestions.value) {
    if (!s.checked || !s.name || declared.has(s.name)) continue
    props.meta.paramDefs.push({
      name: s.name,
      default: s.default,
      required: s.required,
      description: '',
    })
    declared.add(s.name)
  }
  suggestions.value = []
  unresolved.value = []
  reassigned.value = false
  extracted.value = false
}
</script>

<template>
  <div class="form">
    <div class="form__grid">
      <label class="form__field">
        <span class="form__label">
          {{ t('uitasks.fieldId') }} <span v-if="!props.editing" class="form__star">*</span>
        </span>
        <input
          v-model="props.meta.id"
          class="fd-input fd-input--mono form-input"
          type="text"
          :disabled="props.editing"
          placeholder="daily_report"
        />
        <span class="form__hint">{{ t('uitasks.idHint') }}</span>
      </label>

      <label class="form__field">
        <span class="form__label">{{ t('uitasks.fieldName') }} <span class="form__star">*</span></span>
        <input
          v-model="props.meta.name"
          class="fd-input form-input"
          type="text"
          :placeholder="t('uitasks.namePlaceholder')"
        />
      </label>
    </div>

    <label class="form__field">
      <span class="form__label">{{ t('uitasks.fieldDescription') }}</span>
      <input v-model="props.meta.description" class="fd-input form-input" type="text" />
    </label>

    <!-- 动态参数 -->
    <div class="form__field">
      <span class="form__label">{{ t('taskEditor.paramDefsTitle') }}</span>
      <div v-if="props.meta.paramDefs.length" class="defs">
        <div class="defs__head">
          <span class="defs__col">{{ t('taskEditor.paramName') }}</span>
          <span class="defs__col">{{ t('taskEditor.paramDefault') }}</span>
          <span class="defs__col defs__col--req">{{ t('taskEditor.paramRequired') }}</span>
          <span class="defs__col defs__col--desc">{{ t('taskEditor.paramDesc') }}</span>
          <span></span>
        </div>
        <div v-for="(def, index) in props.meta.paramDefs" :key="index" class="defs__row">
          <input
            v-model="def.name"
            class="fd-input fd-input--mono defs__input"
            type="text"
            placeholder="start_date"
          />
          <input
            v-model="def.default"
            class="fd-input fd-input--mono defs__input"
            type="text"
            placeholder="${data_date}"
          />
          <label class="defs__req">
            <input v-model="def.required" type="checkbox" />
          </label>
          <input
            v-model="def.description"
            class="fd-input defs__input"
            type="text"
            :placeholder="t('taskEditor.paramDescPlaceholder')"
          />
          <Btn size="sm" variant="danger" @click="removeParamDef(index)">×</Btn>
        </div>
      </div>
      <div v-else class="defs__empty">{{ t('taskEditor.noParamDefs') }}</div>
      <div class="defs__actions">
        <Btn size="sm" @click="addParamDef">{{ t('taskEditor.addParamDef') }}</Btn>
        <Btn
          v-if="props.extractPayload"
          size="sm"
          :loading="extracting"
          @click="extract"
        >{{ t('taskEditor.extractBtn') }}</Btn>
      </div>

      <!-- 提取建议（按用声明）：diff 后由用户确认合并，不是自动写入 -->
      <div v-if="syntaxError" class="extract extract--warn">
        {{ t('taskEditor.extractSyntax', { error: syntaxError }) }}
      </div>
      <template v-else-if="suggestions.length">
        <div class="extract">
          <div v-for="s in suggestions" :key="s.name" class="extract__row">
            <label class="extract__name">
              <input v-model="s.checked" type="checkbox" />
              <code>{{ s.name }}</code>
            </label>
            <span class="fd-tag" :class="s.required ? 'fd-tag--warning' : 'fd-tag--neutral'">
              {{ s.required ? t('taskEditor.paramRequiredShort') : t('taskEditor.paramOptionalShort') }}
            </span>
            <span v-if="s.default" class="extract__default">
              {{ t('taskEditor.paramDefault') }} <code>{{ s.default }}</code>
            </span>
            <span v-if="s.line !== null" class="extract__line">L{{ s.line }}</span>
          </div>
          <div>
            <Btn size="sm" variant="primary" @click="addSelected">{{ t('taskEditor.extractAdd') }}</Btn>
          </div>
        </div>
        <p v-if="reassigned" class="extract extract--warn">{{ t('taskEditor.extractReassigned') }}</p>
        <p v-if="unresolved.length" class="extract extract--warn">
          {{ t('taskEditor.extractDynamic', { items: unresolved.join('；') }) }}
        </p>
      </template>
      <div v-else-if="extracted" class="extract extract--muted">{{ t('taskEditor.extractNone') }}</div>
      <template v-else>
        <p v-if="reassigned" class="extract extract--warn">{{ t('taskEditor.extractReassigned') }}</p>
        <p v-if="unresolved.length" class="extract extract--warn">
          {{ t('taskEditor.extractDynamic', { items: unresolved.join('；') }) }}
        </p>
      </template>

      <span class="form__hint">{{ t('taskEditor.paramDefsHint') }}</span>
    </div>

    <!-- 调度 + 超时/重试：与旧 SQL 弹窗共用的 SchedulingFields -->
    <SchedulingFields :state="props.meta" />

    <div class="form__field form__field--row">
      <span class="form__label">{{ t('uitasks.fieldEnabled') }}</span>
      <ToggleSwitch v-model="props.meta.enabled" />
    </div>
  </div>
</template>

<style scoped>
.form {
  display: flex;
  flex-direction: column;
  gap: 14px;
}

.form__grid {
  display: grid;
  grid-template-columns: 1fr 1fr;
  gap: 12px;
}

.form__field {
  display: flex;
  flex-direction: column;
  gap: 5px;
  min-width: 0;
}

.form__field--row {
  flex-direction: row;
  align-items: center;
  gap: 12px;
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

.form-input {
  width: 100%;
}

/* 动态参数表 */
.defs {
  display: flex;
  flex-direction: column;
  gap: 6px;
}

.defs__head,
.defs__row {
  display: grid;
  grid-template-columns: minmax(0, 1fr) minmax(0, 1fr) 46px minmax(0, 1.4fr) 34px;
  gap: 6px;
  align-items: center;
}

.defs__col {
  font-size: 11px;
  color: var(--text-faint);
}

.defs__col--req {
  text-align: center;
}

.defs__req {
  display: flex;
  align-items: center;
  justify-content: center;
}

.defs__req input {
  accent-color: var(--accent);
  cursor: pointer;
}

.defs__input {
  width: 100%;
  font-size: 12px;
  min-width: 0;
}

.defs__empty {
  font-size: 11.5px;
  color: var(--text-faint);
}

.defs__actions {
  display: flex;
  gap: 8px;
  flex-wrap: wrap;
}

/* 提取建议面板 */
.extract {
  display: flex;
  flex-direction: column;
  gap: 6px;
  padding: 8px 10px;
  border: 1px dashed var(--border-strong);
  border-radius: var(--radius-sm);
  background: var(--surface-2);
  font-size: 12px;
}

.extract--warn {
  border: none;
  background: none;
  padding: 0;
  color: var(--warning);
  font-size: 11.5px;
  line-height: 1.5;
}

.extract--muted {
  border: none;
  background: none;
  padding: 0;
  color: var(--text-faint);
}

.extract__row {
  display: flex;
  align-items: center;
  gap: 10px;
  flex-wrap: wrap;
}

.extract__name {
  display: inline-flex;
  align-items: center;
  gap: 6px;
  cursor: pointer;
}

.extract__name input {
  accent-color: var(--accent);
}

.extract__name code {
  font-family: var(--font-mono);
  color: var(--text-strong);
}

.extract__default,
.extract__line {
  color: var(--text-faint);
  font-size: 11.5px;
}

.extract__default code {
  font-family: var(--font-mono);
}
</style>
