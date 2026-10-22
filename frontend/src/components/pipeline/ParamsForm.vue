<script setup lang="ts">
/* ============================================================
   ParamsForm：由 pydantic model_json_schema() 生成动态运行表单
   - 支持 integer / number / boolean(switch) / string / enum 单选
   - default 预填、required 星标、title/description 展示、min/max 校验
   - 父组件通过 ref 调 getValues() / validate()
   ============================================================ */
import { computed, reactive } from 'vue'
import { useI18n } from 'vue-i18n'
import { NSelect } from 'naive-ui'
import NumInput from '../NumInput.vue'
import ToggleSwitch from '../notifications/ToggleSwitch.vue'

interface PropSchema {
  type?: string
  title?: string
  description?: string
  default?: unknown
  enum?: unknown[]
  minimum?: number
  maximum?: number
}

interface FieldDef {
  key: string
  title: string
  description?: string
  kind: 'integer' | 'number' | 'boolean' | 'string' | 'enum'
  options: (string | number)[]
  allNumeric: boolean
  required: boolean
  minimum?: number
  maximum?: number
}

const props = defineProps<{
  schema: Record<string, unknown>
}>()

const { t } = useI18n()

const properties = computed<Record<string, PropSchema>>(() =>
  (props.schema.properties ?? {}) as Record<string, PropSchema>,
)

const fields = computed<FieldDef[]>(() => {
  const required = Array.isArray(props.schema.required)
    ? (props.schema.required as unknown[])
        .filter((item): item is string => typeof item === 'string')
        .map((key) => key)
    : []
  return Object.entries(properties.value).map(([key, def]) => {
    const options = Array.isArray(def.enum)
      ? def.enum.filter((v): v is string | number => typeof v === 'string' || typeof v === 'number')
      : []
    const type = typeof def.type === 'string' ? def.type : ''
    const kind: FieldDef['kind'] = options.length
      ? 'enum'
      : type === 'integer' || type === 'number' || type === 'boolean'
        ? type
        : 'string'
    return {
      key,
      title: typeof def.title === 'string' && def.title ? def.title : key,
      description: typeof def.description === 'string' && def.description ? def.description : undefined,
      kind,
      options,
      allNumeric: options.length > 0 && options.every((opt) => typeof opt === 'number'),
      required: required.includes(key),
      minimum: typeof def.minimum === 'number' ? def.minimum : undefined,
      maximum: typeof def.maximum === 'number' ? def.maximum : undefined,
    }
  })
})

/* 原始输入值：boolean 存布尔，其余存字符串（提交时再转型） */
const raw = reactive<Record<string, string | boolean>>({})

for (const field of fields.value) {
  const def = properties.value[field.key]
  if (field.kind === 'boolean') {
    raw[field.key] = typeof def.default === 'boolean' ? def.default : false
  } else {
    raw[field.key] =
      def.default === undefined || def.default === null ? '' : String(def.default)
  }
}

/** 组装提交用 params（空值省略 → 后端走默认值） */
function getValues(): Record<string, unknown> {
  const values: Record<string, unknown> = {}
  for (const field of fields.value) {
    const value = raw[field.key]
    if (field.kind === 'boolean') {
      values[field.key] = value === true
      continue
    }
    if (value === '' || value === undefined) continue
    if (field.kind === 'integer') {
      values[field.key] = Math.trunc(Number(value))
    } else if (field.kind === 'number') {
      values[field.key] = Number(value)
    } else if (field.kind === 'enum' && field.allNumeric) {
      values[field.key] = Number(value)
    } else {
      values[field.key] = value
    }
  }
  return values
}

/** 客户端轻校验：返回首条错误文案，null 表示通过 */
function validate(): string | null {
  for (const field of fields.value) {
    if (field.kind === 'boolean') continue
    const value = raw[field.key]
    if (value === '' || value === undefined) {
      if (field.required) return t('detail.paramRequired', { name: field.title })
      continue
    }
    if (field.kind === 'integer' || field.kind === 'number') {
      const num = Number(value)
      if (Number.isNaN(num)) return t('detail.paramInvalidNumber', { name: field.title })
      if (field.minimum !== undefined && num < field.minimum) {
        return t('detail.paramTooSmall', { name: field.title, min: field.minimum })
      }
      if (field.maximum !== undefined && num > field.maximum) {
        return t('detail.paramTooLarge', { name: field.title, max: field.maximum })
      }
    }
  }
  return null
}

function setBoolean(field: FieldDef, value: boolean): void {
  raw[field.key] = value
}

defineExpose({ getValues, validate })
</script>

<template>
  <div class="pf">
    <div v-for="field in fields" :key="field.key" class="pf__field">
      <!-- boolean → switch -->
      <template v-if="field.kind === 'boolean'">
        <div class="pf__row">
          <label class="pf__label">
            <span class="pf__title">{{ field.title }}<span v-if="field.required" class="pf__star"> *</span></span>
            <span v-if="field.description" class="pf__desc">{{ field.description }}</span>
          </label>
          <ToggleSwitch
            :model-value="raw[field.key] === true"
            @update:model-value="(v: boolean) => setBoolean(field, v)"
          />
        </div>
      </template>

      <!-- enum → 单选下拉（NSelect，全局 naive 主题） -->
      <template v-else-if="field.kind === 'enum'">
        <label class="pf__label pf__label--block">
          <span class="pf__title">{{ field.title }}<span v-if="field.required" class="pf__star"> *</span></span>
          <span v-if="field.description" class="pf__desc">{{ field.description }}</span>
        </label>
        <NSelect
          :value="String(raw[field.key] ?? '')"
          :options="field.options.map((opt) => ({ label: String(opt), value: String(opt) }))"
          @update:value="(v) => (raw[field.key] = String(v))"
        />
      </template>

      <!-- number / integer → NInputNumber 桥接（内部仍存字符串） -->
      <template v-else-if="field.kind === 'integer' || field.kind === 'number'">
        <label class="pf__label pf__label--block">
          <span class="pf__title">{{ field.title }}<span v-if="field.required" class="pf__star"> *</span></span>
          <span v-if="field.description" class="pf__desc">{{ field.description }}</span>
        </label>
        <NumInput
          :model-value="raw[field.key] === '' || raw[field.key] === undefined ? null : Number(raw[field.key])"
          :min="field.minimum"
          :max="field.maximum"
          :step="field.kind === 'integer' ? 1 : undefined"
          @update:model-value="(v) => (raw[field.key] = v === null ? '' : String(v))"
        />
      </template>

      <!-- string -->
      <template v-else>
        <label class="pf__label pf__label--block">
          <span class="pf__title">{{ field.title }}<span v-if="field.required" class="pf__star"> *</span></span>
          <span v-if="field.description" class="pf__desc">{{ field.description }}</span>
        </label>
        <input class="fd-input fd-input--mono pf-input" type="text" v-model="raw[field.key]" />
      </template>
    </div>

    <p v-if="!fields.length" class="pf__empty">{{ t('detail.noParamFields') }}</p>
  </div>
</template>

<style scoped>
.pf {
  display: flex;
  flex-direction: column;
  gap: 16px;
}

.pf__field {
  display: flex;
  flex-direction: column;
  gap: 6px;
}

.pf__row {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 16px;
}

.pf__label--block {
  display: flex;
  flex-direction: column;
  gap: 2px;
}

.pf__title {
  font-size: 13px;
  font-weight: 500;
  color: var(--text-strong);
  letter-spacing: 0.02em;
}

.pf__star {
  color: var(--accent);
}

.pf__desc {
  font-size: 12px;
  color: var(--text-muted);
}

/* 底子在 .fd-input + --mono（styles/shared.css） */
.pf-input {
  width: 100%;
}

.pf__empty {
  font-size: 13px;
  color: var(--text-muted);
}
</style>
