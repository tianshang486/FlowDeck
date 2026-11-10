<script setup lang="ts">
/* ============================================================
   UiTaskEditorView：HTTP 请求 / Python 脚本任务的全屏编辑页
   - 路由：/ui-tasks/new?type=http|python、/ui-tasks/edit/:id
   - 双栏：左配置 / 右「渲染预览 + 真实测试」（可变变量试算）
   - 保存后热注册进调度器（与旧 SQL 弹窗同一后端链路）
   - 刻意不复用 SQL 弹窗：布局差异大，各自独立演进
   ============================================================ */
import { computed, onMounted, reactive, ref, watch } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import { useI18n } from 'vue-i18n'
import {
  createUiPipeline,
  getUiCredentials,
  getUiPipelines,
  renderUiTask,
  testUiHttp,
  testUiPython,
  updateUiPipeline,
} from '../api/client'
import type {
  ApiCredential,
  HttpRequestSpec,
  ParamDef,
  UiHttpTestResult,
  UiPipeline,
  UiPipelineInput,
  UiPythonTestResult,
  UiRenderResult,
  UiTaskType,
} from '../api/types'
import { useAppStore } from '../stores/app'
import { useToast } from '../components/Toast'
import PageHeader from '../components/PageHeader.vue'
import Card from '../components/Card.vue'
import Btn from '../components/Btn.vue'
import Spinner from '../components/Spinner.vue'
import TaskMetaForm from '../components/uitasks/TaskMetaForm.vue'
import ApiTaskForm from '../components/uitasks/ApiTaskForm.vue'
import PythonTaskForm from '../components/uitasks/PythonTaskForm.vue'
import TaskTestPanel from '../components/uitasks/TaskTestPanel.vue'
import NotifySettings from '../components/uitasks/NotifySettings.vue'
import type { EditorMetaState, ExtractPayload } from '../components/uitasks/types'

const route = useRoute()
const router = useRouter()
const appStore = useAppStore()
const toast = useToast()
const { t } = useI18n()

const EDITOR_TYPES: UiTaskType[] = ['http', 'python']

/* ---------------- 任务类型与初始值 ---------------- */

function defaultRequest(): HttpRequestSpec {
  return {
    version: 1,
    method: 'GET',
    url: '',
    query: [],
    headers: [],
    auth: { type: 'none' },
    body: { mode: 'none', json: '', form: [], multipart: [], text: '', content_type: null },
    options: { timeout_seconds: 30, verify_tls: true, follow_redirects: true, max_redirects: 5 },
    verify: { status_codes: '200-299', json_checks: [] },
    response: { truncate_kb: 16, capture_headers: [], store_body: 'json' },
  }
}

/** 用默认值补齐后端下发的规格（旧数据可能缺键） */
function normalizeRequest(raw: HttpRequestSpec | null): HttpRequestSpec {
  const base = defaultRequest()
  if (!raw) return base
  return {
    ...base,
    ...raw,
    auth: { ...base.auth, ...(raw.auth ?? {}) },
    body: { ...base.body, ...(raw.body ?? {}) },
    options: { ...base.options, ...(raw.options ?? {}) },
    verify: { ...base.verify, ...(raw.verify ?? {}) },
    response: { ...base.response, ...(raw.response ?? {}) },
    query: raw.query ?? [],
    headers: raw.headers ?? [],
  }
}

const taskType = ref<UiTaskType>('http')
const editingId = ref<string | null>(null)
const editing = computed(() => editingId.value !== null)

const meta = reactive<EditorMetaState>({
  id: '',
  name: '',
  description: '',
  schedType: 'cron',
  cron: '',
  intervalWeeks: null,
  intervalDays: null,
  intervalHours: null,
  intervalMinutes: null,
  intervalSeconds: null,
  runAt: null,
  timeout: null,
  retries: 0,
  retry_delay: 0,
  concurrency: 'skip',
  enabled: true,
  paramDefs: [],
  notifyEnabled: false,
  notifyWebhook: '',
  notifyFormat: 'auto',
  notifyTemplate: '',
  notifyEmptyPolicy: 'ignore',
  notifyImageEnabled: true,
})

const request = reactive<HttpRequestSpec>(defaultRequest())
const credential = ref('')
const script = ref('')
const credentials = ref<ApiCredential[]>([])

/** 按用声明：把当前任务主体交给 TaskMetaForm 做参数提取（主体为空则按钮隐藏） */
const extractPayload = computed<ExtractPayload | null>(() => {
  if (taskType.value === 'python') {
    if (!script.value.trim()) return null
    return { task_type: 'python', sql_text: script.value, request: null, extra_texts: [] }
  }
  if (taskType.value === 'http') {
    const hasValue = (items: { value: string }[]) => items.some((item) => item.value.trim() !== '')
    const body = request.body
    const hasBody =
      (body.mode === 'json' && body.json.trim() !== '') ||
      (body.mode === 'text' && body.text.trim() !== '') ||
      hasValue(body.form) ||
      hasValue(body.multipart)
    if (!request.url.trim() && !hasValue(request.query) && !hasValue(request.headers) && !hasBody) {
      return null
    }
    return { task_type: 'http', sql_text: '', request, extra_texts: [] }
  }
  return null
})

/* ---------------- 加载 ---------------- */

const loading = ref(true)
const loadError = ref<string | null>(null)

async function load(): Promise<void> {
  loading.value = true
  loadError.value = null
  appStore.begin()
  try {
    const idParam = route.params.id
    if (idParam) {
      const list = await getUiPipelines()
      const row = list.items.find((item) => item.id === String(idParam)) ?? null
      if (!row) throw new Error(t('uitasks.loadFailed'))
      if (!EDITOR_TYPES.includes(row.task_type)) {
        // SQL / 存储过程走旧弹窗，编辑器不接管
        await router.replace('/ui-tasks')
        return
      }
      fillFromRow(row)
    } else {
      const queryType = String(route.query.type ?? 'http')
      taskType.value = EDITOR_TYPES.includes(queryType as UiTaskType)
        ? (queryType as UiTaskType)
        : 'http'
    }
    if (taskType.value === 'http') {
      try {
        const result = await getUiCredentials()
        credentials.value = result.credentials
      } catch {
        // 凭证列表拉取失败不阻塞编辑（保存时后端仍会校验）
        credentials.value = []
      }
    }
  } catch (error) {
    loadError.value = (error as Error).message || t('uitasks.loadFailed')
  } finally {
    loading.value = false
    appStore.end()
  }
}

function fillFromRow(row: UiPipeline): void {
  taskType.value = row.task_type
  editingId.value = row.id
  meta.id = row.id
  meta.name = row.name
  meta.description = row.description ?? ''
  const sched = row.schedule as Record<string, unknown> | null
  if (sched && sched.type === 'interval') {
    meta.schedType = 'interval'
    meta.intervalWeeks = sched.weeks != null ? Number(sched.weeks) : null
    meta.intervalDays = sched.days != null ? Number(sched.days) : null
    meta.intervalHours = sched.hours != null ? Number(sched.hours) : null
    meta.intervalMinutes = sched.minutes != null ? Number(sched.minutes) : null
    meta.intervalSeconds = sched.seconds != null ? Number(sched.seconds) : null
  } else if (sched && sched.type === 'date') {
    meta.schedType = 'date'
    meta.runAt = String(sched.run_at ?? '') || null
  } else if (sched && sched.type === 'cron') {
    meta.schedType = 'cron'
    const c = sched.cron
    meta.cron = Array.isArray(c) ? c.join('\n') : String(c ?? '')
  } else if (row.cron) {
    meta.schedType = 'cron'
    meta.cron = row.cron
  } else {
    meta.schedType = 'none'
  }
  meta.timeout = row.timeout_seconds
  meta.retries = row.retries
  meta.retry_delay = row.retry_delay
  meta.concurrency = (row.concurrency as 'parallel' | 'skip' | 'cancel_previous') ?? 'skip'
  meta.enabled = row.enabled
  meta.notifyEnabled = row.notify_enabled
  meta.notifyWebhook = row.notify_webhook
  meta.notifyFormat = row.notify_format
  meta.notifyTemplate = row.notify_template
  meta.notifyEmptyPolicy = row.notify_empty_policy
  meta.notifyImageEnabled = row.notify_image_enabled
  meta.paramDefs = (row.param_defs ?? []).map((def) => ({
    name: def.name,
    default: def.default ?? '',
    required: def.required,
    description: def.description ?? '',
  }))
  if (row.task_type === 'http') {
    Object.assign(request, normalizeRequest(row.request))
    credential.value = row.credential ?? ''
  } else {
    script.value = row.sql_text
  }
}

onMounted(load)

/* ---------------- 标题 ---------------- */

const title = computed(() => {
  if (taskType.value === 'http') {
    return t(editing.value ? 'taskEditor.titleHttpEdit' : 'taskEditor.titleHttpNew')
  }
  return t(editing.value ? 'taskEditor.titlePythonEdit' : 'taskEditor.titlePythonNew')
})

/* ---------------- 表单校验与提交 ---------------- */

function buildSchedule(): Record<string, unknown> | null {
  if (meta.schedType === 'interval') {
    const pairs: [string, number | null][] = [
      ['weeks', meta.intervalWeeks],
      ['days', meta.intervalDays],
      ['hours', meta.intervalHours],
      ['minutes', meta.intervalMinutes],
      ['seconds', meta.intervalSeconds],
    ]
    const fields: Record<string, number> = {}
    for (const [key, value] of pairs) {
      if (value != null && Number.isFinite(value) && value > 0) fields[key] = value
    }
    return Object.keys(fields).length ? { type: 'interval', ...fields } : null
  }
  if (meta.schedType === 'date') {
    return meta.runAt ? { type: 'date', run_at: meta.runAt } : null
  }
  return null
}

function buildParamDefs(): ParamDef[] | null {
  const defs = meta.paramDefs
    .filter((def) => def.name.trim())
    .map((def) => ({
      name: def.name.trim(),
      default: def.default?.trim() ? def.default.trim() : null,
      required: def.required,
      description: (def.description ?? '').trim(),
    }))
  return defs.length ? defs : null
}

function validateForm(): string | null {
  if (!editing.value) {
    const id = meta.id.trim()
    if (!id) return t('taskEditor.idRequired')
    if (!/^[A-Za-z_][A-Za-z0-9_]*$/.test(id) || id.startsWith('__')) {
      return t('taskEditor.idInvalid')
    }
  }
  if (!meta.name.trim()) return t('taskEditor.nameRequired')

  const seen = new Set<string>()
  for (const def of meta.paramDefs) {
    const name = def.name.trim()
    if (!name) {
      if (def.default || def.description || def.required) return t('taskEditor.paramNameRequired')
      continue
    }
    if (!/^[A-Za-z_][A-Za-z0-9_]*$/.test(name)) return t('taskEditor.paramNameInvalid')
    if (seen.has(name)) return t('taskEditor.paramNameDuplicated')
    seen.add(name)
  }

  if (meta.schedType === 'interval' && !buildSchedule()) return t('uitasks.intervalRequired')
  if (meta.schedType === 'date' && !meta.runAt) return t('uitasks.runAtRequired')
  for (const value of [meta.timeout, meta.retries, meta.retry_delay]) {
    if (value !== null && !(Number.isFinite(value) && value >= 0)) return t('uitasks.numberInvalid')
  }

  if (taskType.value === 'http') {
    if (!request.url.trim()) return t('taskEditor.httpUrlRequired')
    if (!request.verify.status_codes.trim()) return t('taskEditor.httpStatusRequired')
    if (request.auth.type === 'credential' && !credential.value) {
      return t('taskEditor.httpCredentialRequired')
    }
    for (const check of request.verify.json_checks) {
      if (!check.enabled) continue
      if (!check.path.trim()) return t('taskEditor.httpCheckPathRequired')
      if (check.op !== 'exists' && !(check.value ?? '').trim()) {
        return t('taskEditor.httpCheckValueRequired')
      }
    }
  } else if (!script.value.trim()) {
    return t('taskEditor.pyScriptRequired')
  }
  if (meta.notifyEnabled && !meta.notifyWebhook.trim()) {
    return t('uitasks.notifyWebhookRequired')
  }
  return null
}

function buildInput(): UiPipelineInput {
  const useSchedule = meta.schedType === 'interval' || meta.schedType === 'date'
  const input: UiPipelineInput = {
    id: editing.value ? undefined : meta.id.trim(),
    name: meta.name.trim(),
    description: meta.description.trim() || null,
    task_type: taskType.value,
    sql_text: taskType.value === 'python' ? script.value : '',
    params: null,
    datasource: '',
    cron: useSchedule || meta.schedType !== 'cron' ? null : meta.cron.trim() || null,
    schedule: useSchedule ? buildSchedule() : null,
    timeout_seconds: meta.timeout && meta.timeout > 0 ? meta.timeout : null,
    retries: Math.max(0, Math.trunc(meta.retries ?? 0)),
    retry_delay: Math.max(0, meta.retry_delay ?? 0),
    concurrency: meta.concurrency,
    enabled: meta.enabled,
    param_defs: buildParamDefs(),
    notify_enabled: meta.notifyEnabled,
    notify_webhook: meta.notifyWebhook.trim() || null,
    notify_format: meta.notifyFormat,
    notify_template: meta.notifyTemplate.trim() || null,
    notify_empty_policy: meta.notifyEmptyPolicy,
    notify_image_enabled: meta.notifyImageEnabled,
  }
  if (taskType.value === 'http') {
    input.credential = request.auth.type === 'credential' ? credential.value || null : null
    input.request = JSON.parse(JSON.stringify(request)) as HttpRequestSpec
  } else {
    input.credential = null
    input.request = null
  }
  return input
}

const saving = ref(false)

async function submit(): Promise<void> {
  const problem = validateForm()
  if (problem) {
    toast.error(problem)
    return
  }
  saving.value = true
  try {
    const input = buildInput()
    if (editing.value && editingId.value) {
      await updateUiPipeline(editingId.value, input)
      toast.success(t('uitasks.taskUpdated', { name: input.name }))
    } else {
      await createUiPipeline(input)
      toast.success(t('uitasks.taskCreated', { name: input.name }))
    }
    await router.push('/ui-tasks')
  } catch (error) {
    toast.error((error as Error).message || t('uitasks.saveFailed'))
  } finally {
    saving.value = false
  }
}

/* ---------------- 预览 / 测试 ---------------- */

const overrides = ref('')
const renderResult = ref<UiRenderResult | null>(null)
const httpResult = ref<UiHttpTestResult | null>(null)
const pythonResult = ref<UiPythonTestResult | null>(null)
const rendering = ref(false)
const testing = ref(false)
const panelError = ref<string | null>(null)

function parseOverrides(): Record<string, string> | null {
  const out: Record<string, string> = {}
  for (const raw of overrides.value.split('\n')) {
    const line = raw.trim()
    if (!line) continue
    const index = line.indexOf('=')
    if (index <= 0) throw new Error(t('taskEditor.overrideInvalid'))
    out[line.slice(0, index).trim()] = line.slice(index + 1).trim()
  }
  return Object.keys(out).length ? out : null
}

function clearResults(): void {
  renderResult.value = null
  httpResult.value = null
  pythonResult.value = null
  panelError.value = null
}

async function render(): Promise<void> {
  if (rendering.value || testing.value) return
  rendering.value = true
  panelError.value = null
  try {
    const varOverrides = parseOverrides()
    renderResult.value = await renderUiTask({
      task_type: taskType.value as 'http' | 'python',
      sql_text: script.value,
      request: taskType.value === 'http' ? (buildInput().request ?? null) : null,
      credential: request.auth.type === 'credential' ? credential.value || null : null,
      param_defs: buildParamDefs(),
      var_overrides: varOverrides,
    })
  } catch (error) {
    panelError.value = (error as Error).message || t('taskEditor.renderFailed')
  } finally {
    rendering.value = false
  }
}

async function test(): Promise<void> {
  if (rendering.value || testing.value) return
  testing.value = true
  panelError.value = null
  try {
    const varOverrides = parseOverrides()
    if (taskType.value === 'http') {
      pythonResult.value = null
      httpResult.value = await testUiHttp({
        request: (buildInput().request ?? defaultRequest()),
        credential: request.auth.type === 'credential' ? credential.value || null : null,
        param_defs: buildParamDefs(),
        var_overrides: varOverrides,
      })
    } else {
      httpResult.value = null
      pythonResult.value = await testUiPython({
        script: script.value,
        param_defs: buildParamDefs(),
        var_overrides: varOverrides,
      })
    }
  } catch (error) {
    panelError.value = (error as Error).message || t('taskEditor.testFailed')
  } finally {
    testing.value = false
  }
}

/** 输入变化后自动渲染预览（700ms 防抖；只渲染不执行，安全） */
let autoTimer: number | undefined

function scheduleAutoRender(): void {
  if (loading.value) return
  window.clearTimeout(autoTimer)
  autoTimer = window.setTimeout(() => void render(), 700)
}

watch(
  () => [meta.paramDefs, meta.schedType, script.value, request, credential.value],
  () => {
    if (loadError.value) return
    if (taskType.value === 'python' && !script.value.trim()) return
    if (taskType.value === 'http' && !request.url.trim()) return
    scheduleAutoRender()
  },
  { deep: true },
)

function goBack(): void {
  void router.push('/ui-tasks')
}
</script>

<template>
  <div>
    <PageHeader :title="title" :subtitle="t('taskEditor.subtitle')">
      <template #actions>
        <Btn size="sm" @click="goBack">{{ t('taskEditor.back') }}</Btn>
        <Btn size="sm" variant="primary" :loading="saving" @click="submit">
          {{ t('common.save') }}
        </Btn>
      </template>
    </PageHeader>

    <div v-if="loading" class="page-loading">
      <Spinner :size="15" /> {{ t('common.loading') }}
    </div>

    <Card v-else-if="loadError">
      <div class="editor__error">{{ loadError }}</div>
      <div class="editor__error-actions">
        <Btn size="sm" @click="load">{{ t('common.retry') }}</Btn>
        <Btn size="sm" @click="goBack">{{ t('taskEditor.back') }}</Btn>
      </div>
    </Card>

    <div v-else class="editor">
      <!-- 左：配置 -->
      <Card class="editor__col">
        <div class="editor__col-title">
          <span class="fd-tag" :class="taskType === 'http' ? 'fd-tag--info' : 'fd-tag--success'">
            {{ taskType === 'http' ? t('uitasks.typeHttp') : t('uitasks.typePython') }}
          </span>
          <span class="editor__col-name">{{ meta.name || meta.id }}</span>
        </div>

        <TaskMetaForm :meta="meta" :editing="editing" :extract-payload="extractPayload" />

        <ApiTaskForm
          v-if="taskType === 'http'"
          v-model:credential="credential"
          :request="request"
          :credentials="credentials"
        />
        <template v-else>
          <PythonTaskForm v-model="script" />
          <NotifySettings
            :state="meta"
            :task-type="taskType"
            :task-name="meta.name"
            :task-id="meta.id"
          />
        </template>
      </Card>

      <!-- 右：预览与测试 -->
      <Card class="editor__col editor__col--panel">
        <div class="editor__col-title">{{ t('taskEditor.panelTitle') }}</div>
        <TaskTestPanel
          v-model:overrides="overrides"
          :mode="taskType === 'http' ? 'http' : 'python'"
          :render-result="renderResult"
          :http-result="httpResult"
          :python-result="pythonResult"
          :rendering="rendering"
          :testing="testing"
          :panel-error="panelError"
          @render="render"
          @test="test"
        />
        <div class="editor__panel-foot">
          <Btn size="sm" @click="clearResults">{{ t('common.refresh') }}</Btn>
        </div>
      </Card>
    </div>
  </div>
</template>

<style scoped>
.editor {
  display: grid;
  grid-template-columns: minmax(0, 1.25fr) minmax(0, 1fr);
  gap: 16px;
  align-items: start;
}

@media (max-width: 1180px) {
  .editor {
    grid-template-columns: minmax(0, 1fr);
  }
}

.editor__col {
  min-width: 0;
  display: flex;
  flex-direction: column;
  gap: 14px;
}

.editor__col--panel {
  position: sticky;
  top: calc(var(--topbar-height) + 16px);
  max-height: calc(100vh - var(--topbar-height) - 32px);
  overflow: auto;
}

.editor__col-title {
  display: flex;
  align-items: center;
  gap: 8px;
  font-size: 12.5px;
  letter-spacing: 0.04em;
  color: var(--text-muted);
}

.editor__col-name {
  color: var(--text-strong);
  font-weight: 600;
}

.editor__panel-foot {
  display: flex;
  justify-content: flex-end;
}

.editor__error {
  padding: 10px 12px;
  border: 1px solid var(--danger-soft);
  border-left: 3px solid var(--danger);
  border-radius: var(--radius-sm);
  background: var(--danger-soft);
  color: var(--danger);
  font-size: 12.5px;
  line-height: 1.6;
}

.editor__error-actions {
  display: flex;
  gap: 8px;
  margin-top: 12px;
}
</style>
