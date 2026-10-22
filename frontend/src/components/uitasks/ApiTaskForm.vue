<script setup lang="ts">
/* ============================================================
   ApiTaskForm：HTTP 请求规格编辑（方法 / URL / 查询 / 头 / 体 / 认证 /
   发送选项 / 成功判定 / 响应留档）
   - 直接就地修改父组件传入的 request / credential
   - query / headers / body.form / body.multipart 复用 KeyValueEditor
   - body.mode 切换编辑区；json 文本保存时由后端做语法校验（422 带位置）
   ============================================================ */
import { computed } from 'vue'
import { useI18n } from 'vue-i18n'
import { NSelect } from 'naive-ui'
import CodeArea from './CodeArea.vue'
import KeyValueEditor from './KeyValueEditor.vue'
import JsonChecksEditor from './JsonChecksEditor.vue'
import TagRadioGroup from '../TagRadioGroup.vue'
import NumInput from '../NumInput.vue'
import type {
  ApiCredential,
  HttpAuthType,
  HttpBodyMode,
  HttpMethod,
  HttpRequestSpec,
} from '../../api/types'

const props = defineProps<{
  request: HttpRequestSpec
  credentials: ApiCredential[]
}>()

/** 凭证名为基本类型，用 v-model 与父组件同步（切回无认证时需清空） */
const credential = defineModel<string>('credential', { default: '' })

const { t } = useI18n()

const METHODS: HttpMethod[] = ['GET', 'POST', 'PUT', 'PATCH', 'DELETE', 'HEAD', 'OPTIONS']

const BODY_MODES: { value: HttpBodyMode; label: string }[] = [
  { value: 'none', label: 'bodyNone' },
  { value: 'json', label: 'bodyJson' },
  { value: 'form', label: 'bodyForm' },
  { value: 'multipart', label: 'bodyMultipart' },
  { value: 'text', label: 'bodyText' },
]

/** 认证 / 请求体标签组选项（computed：切换界面语言后文案实时更新） */
const authOptions = computed(() => [
  { value: 'none', label: t('taskEditor.authNone'), tone: 'neutral' as const },
  { value: 'credential', label: t('taskEditor.authCredential'), tone: 'info' as const },
])

const bodyOptions = computed(() =>
  BODY_MODES.map((mode) => ({
    value: mode.value,
    label: t(`taskEditor.${mode.label}`),
    tone: 'neutral' as const,
  }))
)

const STORE_MODES = [
  { value: 'json', label: 'storeJson' },
  { value: 'text', label: 'storeText' },
  { value: 'none', label: 'storeNone' },
] as const

/** capture_headers 以「每行一个」文本编辑，落到数组 */
const captureText = computed({
  get: () => props.request.response.capture_headers.join('\n'),
  set: (value: string) => {
    props.request.response.capture_headers = value
      .split('\n')
      .map((line) => line.trim())
      .filter(Boolean)
  },
})

/** 认证方式切换：先落位新类型，切回「无认证」时清空凭证名（后端要求二选一） */
function onAuthChange(value: string): void {
  props.request.auth.type = value as HttpAuthType
  if (props.request.auth.type === 'none') credential.value = ''
}

/** 凭证下拉选项：首项为「不使用凭证」（空值） */
const credentialOptions = computed(() => [
  { label: t('taskEditor.noCredentials'), value: '' },
  ...props.credentials.map((cred) => ({ label: `${cred.name} · ${cred.summary}`, value: cred.name })),
])

/** 留档格式下拉选项 */
const storeOptions = computed(() =>
  STORE_MODES.map((mode) => ({ label: t(`taskEditor.${mode.label}`), value: mode.value })),
)
</script>

<template>
  <div class="api">
    <!-- 方法与 URL -->
    <div class="api__row api__row--url">
      <label class="form__field api__method">
        <span class="form__label">{{ t('taskEditor.httpMethod') }}</span>
        <select v-model="props.request.method" class="fd-input fd-input--mono form-input">
          <option v-for="m in METHODS" :key="m" :value="m">{{ m }}</option>
        </select>
      </label>
      <label class="form__field">
        <span class="form__label">{{ t('taskEditor.httpUrl') }} <span class="form__star">*</span></span>
        <input
          v-model="props.request.url"
          class="fd-input fd-input--mono form-input"
          type="text"
          spellcheck="false"
          :placeholder="t('taskEditor.httpUrlPlaceholder')"
        />
        <span class="form__hint">{{ t('taskEditor.httpUrlHint') }}</span>
      </label>
    </div>

    <!-- 认证 -->
    <div class="api__grid">
      <div class="form__field">
        <span class="form__label">{{ t('taskEditor.httpAuth') }}</span>
        <TagRadioGroup
          :model-value="props.request.auth.type"
          :options="authOptions"
          @update:model-value="onAuthChange"
        />
      </div>

      <!-- div 而非 label：避免点提示文字时 label 把点击转发给 NSelect 误开下拉 -->
      <div class="form__field">
        <span class="form__label">
          {{ t('taskEditor.httpCredential') }}
          <span v-if="props.request.auth.type === 'credential'" class="form__star">*</span>
        </span>
        <NSelect
          :value="credential"
          :options="credentialOptions"
          :disabled="props.request.auth.type !== 'credential'"
          @update:value="(v) => (credential = String(v))"
        />
        <span class="form__hint">{{ t('taskEditor.httpCredentialHint') }}</span>
      </div>
    </div>

    <!-- 查询参数 / 请求头 -->
    <div class="form__field">
      <span class="form__label">{{ t('taskEditor.httpQuery') }}</span>
      <KeyValueEditor :items="props.request.query" />
    </div>

    <div class="form__field">
      <span class="form__label">{{ t('taskEditor.httpHeaders') }}</span>
      <KeyValueEditor :items="props.request.headers" />
    </div>

    <!-- 请求体 -->
    <div class="form__field">
      <span class="form__label">{{ t('taskEditor.httpBodyMode') }}</span>
      <TagRadioGroup
        :model-value="props.request.body.mode"
        :options="bodyOptions"
        @update:model-value="(v) => (props.request.body.mode = v as HttpBodyMode)"
      />
    </div>

    <div v-if="props.request.body.mode === 'json'" class="form__field">
      <span class="form__label">{{ t('taskEditor.httpBody') }}</span>
      <CodeArea v-model="props.request.body.json" :rows="8" placeholder='{&#10;  "date": "${data_date}"&#10;}' />
      <span class="form__hint">{{ t('taskEditor.httpJsonHint') }}</span>
    </div>

    <div v-if="props.request.body.mode === 'form'" class="form__field">
      <span class="form__label">{{ t('taskEditor.httpBody') }}</span>
      <KeyValueEditor :items="props.request.body.form" />
    </div>

    <div v-if="props.request.body.mode === 'multipart'" class="form__field">
      <span class="form__label">{{ t('taskEditor.httpBody') }}</span>
      <KeyValueEditor :items="props.request.body.multipart" />
    </div>

    <div v-if="props.request.body.mode === 'text'" class="form__field">
      <span class="form__label">{{ t('taskEditor.httpBody') }}</span>
      <CodeArea v-model="props.request.body.text" :rows="6" />
      <label class="form__field">
        <span class="form__label">{{ t('taskEditor.httpTextContentType') }}</span>
        <input
          v-model="props.request.body.content_type"
          class="fd-input fd-input--mono form-input"
          type="text"
          placeholder="text/plain"
        />
      </label>
    </div>

    <!-- 发送选项 -->
    <div class="form__field">
      <span class="form__label">{{ t('taskEditor.httpOptions') }}</span>
      <div class="api__grid api__grid--3">
        <label class="form__field">
          <span class="form__label">{{ t('uitasks.fieldTimeout') }}</span>
          <NumInput v-model="props.request.options.timeout_seconds" :min="1" :fallback="30" />
        </label>
        <label class="form__field">
          <span class="form__label">{{ t('taskEditor.httpMaxRedirects') }}</span>
          <NumInput
            v-model="props.request.options.max_redirects"
            :min="0"
            :fallback="5"
            :disabled="!props.request.options.follow_redirects"
          />
        </label>
        <div class="api__switches">
          <label class="api__switch">
            <input v-model="props.request.options.verify_tls" type="checkbox" />
            <span>{{ t('taskEditor.httpVerifyTls') }}</span>
          </label>
          <label class="api__switch">
            <input v-model="props.request.options.follow_redirects" type="checkbox" />
            <span>{{ t('taskEditor.httpFollowRedirects') }}</span>
          </label>
        </div>
      </div>
    </div>

    <!-- 成功判定 -->
    <div class="form__field">
      <span class="form__label">{{ t('taskEditor.httpVerify') }}</span>
      <label class="form__field">
        <span class="form__label">{{ t('taskEditor.httpStatusCodes') }} <span class="form__star">*</span></span>
        <input
          v-model="props.request.verify.status_codes"
          class="fd-input fd-input--mono form-input"
          type="text"
          placeholder="200-299"
        />
        <span class="form__hint">{{ t('taskEditor.httpStatusCodesHint') }}</span>
      </label>
    </div>

    <div class="form__field">
      <span class="form__label">{{ t('taskEditor.httpJsonChecks') }}</span>
      <JsonChecksEditor :checks="props.request.verify.json_checks" />
      <span class="form__hint">{{ t('taskEditor.httpCheckPathHint') }}</span>
    </div>

    <!-- 响应留档 -->
    <div class="form__field">
      <span class="form__label">{{ t('taskEditor.httpResponse') }}</span>
      <div class="api__grid api__grid--3">
        <label class="form__field">
          <span class="form__label">{{ t('taskEditor.httpTruncateKb') }}</span>
          <NumInput v-model="props.request.response.truncate_kb" :min="0" :fallback="16" />
        </label>
        <div class="form__field">
          <span class="form__label">{{ t('taskEditor.httpStoreBody') }}</span>
          <NSelect
            :value="props.request.response.store_body"
            :options="storeOptions"
            @update:value="(v) => (props.request.response.store_body = v as typeof props.request.response.store_body)"
          />
        </div>
        <div class="api__capturebox">
          <label class="form__field">
            <span class="form__label">{{ t('taskEditor.httpCaptureHeaders') }}</span>
            <textarea
              v-model="captureText"
              class="fd-input fd-input--mono api__capture"
              rows="3"
              placeholder="Content-Type&#10;X-Request-Id"
            ></textarea>
          </label>
          <span class="form__hint">{{ t('taskEditor.httpCaptureHeadersHint') }}</span>
        </div>
      </div>
    </div>
  </div>
</template>

<style scoped>
.api {
  display: flex;
  flex-direction: column;
  gap: 14px;
}

.api__row {
  display: flex;
  gap: 12px;
}

.api__row--url {
  align-items: flex-start;
}

.api__row--url .form__field:last-child {
  flex: 1;
  min-width: 0;
}

.api__method {
  width: 128px;
  flex: none;
}

.api__grid {
  display: grid;
  grid-template-columns: 1fr 1fr;
  gap: 12px;
  align-items: start;
}

.api__grid--3 {
  grid-template-columns: 1fr 1fr 1.2fr;
}

.form__field {
  display: flex;
  flex-direction: column;
  gap: 5px;
  min-width: 0;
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

.api__switches {
  display: flex;
  flex-direction: column;
  gap: 8px;
  padding-top: 22px;
}

.api__switch {
  display: flex;
  align-items: center;
  gap: 8px;
  font-size: 12.5px;
  color: var(--text);
  cursor: pointer;
}

.api__switch input {
  accent-color: var(--accent);
  cursor: pointer;
}

.api__capturebox {
  display: flex;
  flex-direction: column;
  gap: 5px;
}

.api__capture {
  width: 100%;
  font-size: 12px;
  line-height: 1.5;
  resize: vertical;
}
</style>
