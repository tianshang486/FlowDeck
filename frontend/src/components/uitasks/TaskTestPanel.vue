<script setup lang="ts">
/* ============================================================
   TaskTestPanel：右栏「渲染预览 + 真实测试」面板
   - 渲染预览：只渲染不执行（http 出脱敏请求 / python 出渲染后脚本）
   - 测试：真实执行一次（失败也展示 200 带回的 ok:false 详情）
   - 变量试算：临时覆盖变量值（每行 变量名=值），仅作用于预览/测试
   ============================================================ */
import { computed } from 'vue'
import { useI18n } from 'vue-i18n'
import Btn from '../Btn.vue'
import Spinner from '../Spinner.vue'
import PrettyJson from '../pipeline/PrettyJson.vue'
import type {
  UiHttpTestResult,
  UiPythonTestResult,
  UiRenderResult,
} from '../../api/types'

const props = defineProps<{
  mode: 'http' | 'python'
  renderResult: UiRenderResult | null
  httpResult: UiHttpTestResult | null
  pythonResult: UiPythonTestResult | null
  rendering: boolean
  testing: boolean
  /** 渲染/测试请求本身的失败信息（非任务失败） */
  panelError: string | null
}>()

const emit = defineEmits<{ render: []; test: [] }>()

const overrides = defineModel<string>('overrides', { default: '' })

const { t } = useI18n()

const preview = computed(() => props.renderResult?.request ?? props.httpResult?.preview ?? null)

/** 响应头 / 请求头展示为“每行一个 Name: Value” */
function headerText(headers: Record<string, string> | undefined): string {
  if (!headers) return ''
  return Object.entries(headers)
    .map(([key, value]) => `${key}: ${value}`)
    .join('\n')
}

const responseHeaderText = computed(() => headerText(props.httpResult?.output?.response_headers))

type CheckItem = {
  path: string
  op: string
  expected?: unknown
  actual?: unknown
  passed: boolean
  error?: string
}

const checks = computed<CheckItem[]>(() => {
  const raw = props.httpResult?.output?.verify?.checks
  return Array.isArray(raw) ? (raw as CheckItem[]) : []
})

const bodyPreview = computed(() => {
  const body = props.httpResult?.output?.body
  return body === undefined ? null : body
})
</script>

<template>
  <div class="panel">
    <!-- 工具条 -->
    <div class="panel__bar">
      <Btn size="sm" variant="ghost" :loading="props.rendering" :disabled="props.testing" @click="emit('render')">
        {{ t('taskEditor.renderBtn') }}
      </Btn>
      <Btn size="sm" variant="primary" :loading="props.testing" :disabled="props.rendering" @click="emit('test')">
        {{ props.mode === 'http' ? t('taskEditor.testHttpBtn') : t('taskEditor.testPythonBtn') }}
      </Btn>
    </div>

    <!-- 变量试算 -->
    <div class="panel__override">
      <span class="panel__label">{{ t('taskEditor.overrideTitle') }}</span>
      <textarea
        v-model="overrides"
        class="fd-input fd-input--mono panel__override-input"
        rows="2"
        :placeholder="t('taskEditor.overridePlaceholder')"
        spellcheck="false"
      ></textarea>
      <span class="panel__hint">{{ t('taskEditor.overrideHint') }}</span>
    </div>

    <div v-if="props.rendering" class="panel__loading">
      <Spinner :size="14" /> {{ t('taskEditor.rendering') }}
    </div>

    <!-- 请求本身的错误（配置非法 / 网络失败等） -->
    <div v-if="props.panelError" class="panel__error">{{ props.panelError }}</div>

    <!-- ---------------- 渲染预览 ---------------- -->
    <template v-if="props.renderResult">
      <template v-if="props.mode === 'http'">
        <div v-if="preview" class="block">
          <div class="block__title">{{ t('taskEditor.requestPreview') }}</div>
          <div class="block__line">
            <span class="method">{{ preview.method }}</span>
            <code class="url">{{ preview.url }}</code>
          </div>
          <div v-if="Object.keys(preview.headers).length" class="kvview">
            <div class="kvview__title">{{ t('taskEditor.httpHeaders') }}</div>
            <pre class="kvview__body">{{ headerText(preview.headers) }}</pre>
          </div>
          <div v-if="Object.keys(preview.query).length" class="kvview">
            <div class="kvview__title">{{ t('taskEditor.httpQuery') }}</div>
            <pre class="kvview__body">{{ headerText(preview.query) }}</pre>
          </div>
          <div v-if="preview.body_text" class="kvview">
            <div class="kvview__title">{{ t('taskEditor.httpBody') }}</div>
            <pre class="kvview__body">{{ preview.body_text }}</pre>
          </div>
          <div v-else-if="preview.form.length || preview.multipart.length" class="kvview">
            <div class="kvview__title">{{ t('taskEditor.httpBody') }}</div>
            <pre class="kvview__body">{{
              headerText(
                Object.fromEntries(
                  (preview.form.length ? preview.form : preview.multipart).map(([k, v]) => [k, v]),
                ),
              )
            }}</pre>
          </div>
        </div>
      </template>

      <template v-else>
        <div class="block">
          <div class="block__title">
            {{ t('taskEditor.scriptPreview') }}
            <span v-if="props.renderResult.syntax_ok" class="fd-tag fd-tag--success">
              {{ t('taskEditor.syntaxOk') }}
            </span>
            <span v-else class="fd-tag fd-tag--danger">{{ t('taskEditor.syntaxFail') }}</span>
          </div>
          <pre class="block__code">{{ props.renderResult.script }}</pre>
          <div v-if="props.renderResult.error" class="block__error">{{ props.renderResult.error }}</div>
        </div>
      </template>
    </template>

    <!-- ---------------- HTTP 测试结果 ---------------- -->
    <template v-if="props.mode === 'http' && props.httpResult">
      <div class="block">
        <div class="block__title">
          {{ t('taskEditor.testHttpBtn') }}
          <span
            class="fd-tag"
            :class="props.httpResult.ok ? 'fd-tag--success' : 'fd-tag--danger'"
          >
            {{ props.httpResult.ok ? t('taskEditor.verifyPassed') : t('taskEditor.verifyFailed') }}
          </span>
        </div>

        <div class="metrics">
          <span class="metrics__item">
            {{ t('taskEditor.previewStatus') }}:
            <strong>{{ props.httpResult.status_code ?? '—' }}</strong>
          </span>
          <span class="metrics__item">
            {{ t('taskEditor.previewElapsed') }}:
            <strong>{{ props.httpResult.elapsed_ms }} ms</strong>
          </span>
        </div>

        <div v-if="props.httpResult.error" class="block__error">{{ props.httpResult.error }}</div>

        <div v-if="checks.length" class="kvview">
          <div class="kvview__title">{{ t('taskEditor.verifyChecks') }}</div>
          <div
            v-for="(check, index) in checks"
            :key="index"
            class="check"
            :class="check.passed ? 'check--ok' : 'check--fail'"
          >
            <code class="check__path">{{ check.path }}</code>
            <span class="check__op">{{ check.op }}</span>
            <span v-if="check.passed" class="check__res">✓</span>
            <span v-else class="check__res">{{ check.error || `${check.actual} ≠ ${check.expected}` }}</span>
          </div>
        </div>

        <div v-if="responseHeaderText" class="kvview">
          <div class="kvview__title">{{ t('taskEditor.responseHeaders') }}</div>
          <pre class="kvview__body">{{ responseHeaderText }}</pre>
        </div>

        <div v-if="props.httpResult.output" class="kvview">
          <div class="kvview__title">
            {{ t('taskEditor.responseBody') }}
            <span v-if="props.httpResult.output.body_truncated" class="kvview__note">
              {{ t('taskEditor.bodyTruncated') }}
            </span>
          </div>
          <PrettyJson :value="bodyPreview" max-height="320px" />
        </div>
      </div>
    </template>

    <!-- ---------------- Python 测试结果 ---------------- -->
    <template v-if="props.mode === 'python' && props.pythonResult">
      <div class="block">
        <div class="block__title">
          {{ t('taskEditor.testPythonBtn') }}
          <span class="fd-tag" :class="props.pythonResult.ok ? 'fd-tag--success' : 'fd-tag--danger'">
            {{ props.pythonResult.ok ? t('taskEditor.verifyPassed') : t('taskEditor.verifyFailed') }}
          </span>
          <span class="metrics__item metrics__item--inline">
            {{ t('taskEditor.previewElapsed') }}:
            <strong>{{ props.pythonResult.elapsed_ms }} ms</strong>
          </span>
        </div>

        <div v-if="props.pythonResult.error" class="block__error">{{ props.pythonResult.error }}</div>

        <div class="kvview">
          <div class="kvview__title">{{ t('taskEditor.pyResult') }}</div>
          <PrettyJson :value="props.pythonResult.result" max-height="240px" />
        </div>

        <div class="kvview">
          <div class="kvview__title">{{ t('taskEditor.pyLogs') }}</div>
          <pre v-if="props.pythonResult.logs.length" class="kvview__body">{{ props.pythonResult.logs.join('\n') }}</pre>
          <div v-else class="kvview__note">{{ t('taskEditor.pyNoLogs') }}</div>
        </div>
      </div>
    </template>

    <!-- 空态 -->
    <div
      v-if="!props.rendering && !props.renderResult && !props.httpResult && !props.pythonResult && !props.panelError"
      class="panel__empty"
    >
      {{ t('taskEditor.panelEmpty') }}
    </div>
  </div>
</template>

<style scoped>
.panel {
  display: flex;
  flex-direction: column;
  gap: 12px;
  min-width: 0;
}

.panel__bar {
  display: flex;
  gap: 8px;
}

.panel__override {
  display: flex;
  flex-direction: column;
  gap: 5px;
}

.panel__label {
  font-size: 12px;
  color: var(--text-muted);
}

.panel__override-input {
  width: 100%;
  font-size: 12px;
  line-height: 1.5;
  resize: vertical;
}

.panel__hint {
  font-size: 11px;
  color: var(--text-faint);
}

.panel__loading {
  display: flex;
  align-items: center;
  gap: 8px;
  font-size: 12.5px;
  color: var(--text-muted);
}

.panel__error {
  padding: 9px 11px;
  border: 1px solid var(--danger-soft);
  border-left: 3px solid var(--danger);
  border-radius: var(--radius-sm);
  background: var(--danger-soft);
  color: var(--danger);
  font-size: 11.5px;
  line-height: 1.6;
  word-break: break-word;
}

.panel__empty {
  padding: 18px 14px;
  border: 1px dashed var(--border-strong);
  border-radius: var(--radius-md);
  color: var(--text-faint);
  font-size: 12px;
  line-height: 1.6;
  text-align: center;
}

.block {
  display: flex;
  flex-direction: column;
  gap: 9px;
  padding: 12px;
  border: 1px solid var(--border);
  border-radius: var(--radius-md);
  background: var(--surface-2);
  min-width: 0;
}

.block__title {
  display: flex;
  align-items: center;
  gap: 8px;
  flex-wrap: wrap;
  font-size: 12px;
  letter-spacing: 0.04em;
  color: var(--text-muted);
}

.block__line {
  display: flex;
  align-items: baseline;
  gap: 8px;
  flex-wrap: wrap;
}

.method {
  font-family: var(--font-mono);
  font-size: 12px;
  font-weight: 600;
  color: var(--accent);
}

.url {
  font-family: var(--font-mono);
  font-size: 12px;
  color: var(--info);
  word-break: break-all;
}

.block__code {
  margin: 0;
  max-height: 340px;
  overflow: auto;
  padding: 10px 12px;
  border: 1px solid var(--border);
  border-radius: var(--radius-sm);
  background: var(--bg-soft);
  font-family: var(--font-mono);
  font-size: 12px;
  line-height: 1.6;
  white-space: pre;
  color: var(--text);
}

.block__error {
  padding: 9px 11px;
  border: 1px solid var(--danger-soft);
  border-left: 3px solid var(--danger);
  border-radius: var(--radius-sm);
  background: var(--danger-soft);
  color: var(--danger);
  font-size: 11.5px;
  line-height: 1.6;
  word-break: break-word;
}

.metrics {
  display: flex;
  gap: 16px;
  flex-wrap: wrap;
}

.metrics__item {
  font-size: 12px;
  color: var(--text-muted);
}

.metrics__item strong {
  color: var(--text-strong);
  font-variant-numeric: tabular-nums;
}

.metrics__item--inline {
  margin-left: auto;
}

.kvview {
  display: flex;
  flex-direction: column;
  gap: 5px;
  min-width: 0;
}

.kvview__title {
  font-size: 11.5px;
  color: var(--text-muted);
}

.kvview__note {
  font-size: 11px;
  color: var(--text-faint);
}

.kvview__body {
  margin: 0;
  max-height: 220px;
  overflow: auto;
  padding: 9px 11px;
  border: 1px solid var(--border);
  border-radius: var(--radius-sm);
  background: var(--bg-soft);
  font-family: var(--font-mono);
  font-size: 11.5px;
  line-height: 1.6;
  white-space: pre-wrap;
  word-break: break-all;
  color: var(--text);
}

.check {
  display: flex;
  align-items: baseline;
  gap: 8px;
  font-size: 11.5px;
  flex-wrap: wrap;
}

.check__path {
  font-family: var(--font-mono);
  color: var(--info);
}

.check__op {
  color: var(--text-faint);
}

.check__res {
  color: var(--text);
  word-break: break-all;
}

.check--ok .check__res {
  color: var(--success);
}

.check--fail .check__res {
  color: var(--danger);
}
</style>
