/* ============================================================
   FlowDeck API 客户端：fetch 封装 + 全部端点调用 + WS 日志流
   ------------------------------------------------------------
   - 401 交给浏览器原生 Basic 认证：弹出小窗口访问受保护端点，
     认证成功后浏览器缓存凭证，回探成功即自动刷新页面。
   - 非 2xx 抛 ApiError（解析 FastAPI {detail}）。
   ============================================================ */

import type {
  ApiCredential,
  BackfillResult,
  CleanupResult,
  DashboardSummary,
  HealthInfo,
  HttpRequestSpec,
  LogLine,
  NotificationRule,
  NotificationRuleInput,
  NotificationRulesPage,
  ParamDef,
  PipelineDetail,
  PipelineListItem,
  PipelinePausedResult,
  PipelineStats,
  RerunResult,
  Run,
  RunDetail,
  RunPipelineInput,
  RunPipelineResult,
  RunsPage,
  RunsQuery,
  ScheduleExceptionInput,
  ScheduleExceptionItem,
  StorageStats,
  SystemSettings,
  SystemSettingsUpdate,
  TaskRun,
  TriggerDisabledResult,
  TriggerNextRuns,
  UiHttpTestResult,
  UiNotifyEmptyPolicy,
  UiNotifyFormat,
  UiNotifyTestResult,
  UiPipeline,
  UiPipelineInput,
  UiPreviewResult,
  UiPythonTestResult,
  UiRenderResult,
  UiParamExtractResult,
  UiTaskType,
  WebhookImportResult,
  WebhookRobot,
  WebhookRobotInput,
  WebhookRobotsPage,
} from './types'

const API_BASE = '/api'

/* ---------------- 错误 ---------------- */

export class ApiError extends Error {
  readonly status: number
  readonly detail: unknown

  constructor(status: number, message: string, detail?: unknown) {
    super(message)
    this.name = 'ApiError'
    this.status = status
    this.detail = detail
  }
}

/** 从 FastAPI 错误体 {detail} 中提取可读信息 */
function extractErrorMessage(status: number, data: unknown): string {
  if (data && typeof data === 'object' && 'detail' in data) {
    const detail = (data as { detail: unknown }).detail
    if (typeof detail === 'string') return detail
    if (Array.isArray(detail)) {
      // pydantic 校验错误数组 → 拼接字段与提示
      return detail
        .map((item) => {
          if (item && typeof item === 'object' && 'msg' in item) {
            const loc = 'loc' in item && Array.isArray(item.loc) ? item.loc.join('.') : ''
            return loc ? `${loc}: ${String(item.msg)}` : String(item.msg)
          }
          return String(item)
        })
        .join('；')
    }
  }
  return `请求失败（HTTP ${status}）`
}

/* ---------------- 401：浏览器原生 Basic 认证 ---------------- */

let authPending = false

const sleep = (ms: number) => new Promise<void>((resolve) => setTimeout(resolve, ms))

/** 触发浏览器原生 Basic 认证弹窗，认证成功后自动刷新页面 */
function triggerBasicAuth(): void {
  if (authPending) return
  authPending = true

  // 浏览器仅对顶层导航弹出原生认证框：新开小窗口访问受保护端点
  const popup = window.open(
    `${API_BASE}/pipelines`,
    '_blank',
    'width=420,height=320',
  )

  if (!popup) {
    // 弹窗被拦截 → 当前页导航触发认证框（认证后按浏览器返回回到控制台）
    const back = encodeURIComponent(location.pathname + location.search)
    location.assign(`${API_BASE}/pipelines?_flowdeck_auth=1&return=${back}`)
    return
  }

  void (async () => {
    const deadline = Date.now() + 5 * 60_000
    while (Date.now() < deadline) {
      await sleep(1500)
      try {
        // 回探：认证成功后浏览器会自动携带缓存的 Authorization
        const probe = await fetch(`${API_BASE}/pipelines`)
        if (probe.ok) {
          popup.close()
          location.reload()
          return
        }
      } catch {
        /* 网络波动，继续等待 */
      }
      if (popup.closed) {
        authPending = false
        return
      }
    }
    authPending = false
  })()
}

/* ---------------- 核心 fetch 封装 ---------------- */

interface RequestOptions {
  method?: 'GET' | 'POST' | 'PUT' | 'DELETE'
  body?: unknown
  query?: Record<string, string | number | undefined>
  signal?: AbortSignal
}

function buildUrl(path: string, query?: RequestOptions['query']): string {
  const url = new URL(`${API_BASE}${path}`, location.origin)
  if (query) {
    for (const [key, value] of Object.entries(query)) {
      if (value !== undefined && value !== '') url.searchParams.set(key, String(value))
    }
  }
  return url.toString()
}

async function request<T>(path: string, options: RequestOptions = {}): Promise<T> {
  const { method = 'GET', body, query, signal } = options

  const headers: Record<string, string> = {}
  let payload: string | undefined
  if (body !== undefined) {
    headers['Content-Type'] = 'application/json'
    payload = JSON.stringify(body)
  }

  const response = await fetch(buildUrl(path, query), {
    method,
    headers,
    body: payload,
    signal,
  })

  if (response.status === 401) {
    triggerBasicAuth()
    throw new ApiError(401, '需要登录：请在弹出的认证窗口中完成 Basic 认证')
  }

  if (!response.ok) {
    let data: unknown = null
    try {
      data = await response.json()
    } catch {
      /* 响应体不是 JSON 时保持 null */
    }
    throw new ApiError(response.status, extractErrorMessage(response.status, data), data)
  }

  // 204 或空体
  if (response.status === 204) return undefined as T

  const contentType = response.headers.get('content-type') ?? ''
  if (contentType.includes('application/json')) {
    return (await response.json()) as T
  }
  return (await response.text()) as unknown as T
}

/* ---------------- Pipelines ---------------- */

export function getPipelines(signal?: AbortSignal): Promise<{ pipelines: PipelineListItem[] }> {
  return request<{ pipelines: PipelineListItem[] }>('/pipelines', { signal })
}

export function getPipeline(id: string, signal?: AbortSignal): Promise<PipelineDetail> {
  return request<PipelineDetail>(`/pipelines/${encodeURIComponent(id)}`, { signal })
}

export function runPipeline(
  id: string,
  params: Record<string, unknown> | null,
): Promise<RunPipelineResult> {
  return request<RunPipelineResult>(`/pipelines/${encodeURIComponent(id)}/run`, {
    method: 'POST',
    body: { params } satisfies RunPipelineInput,
  })
}

export function getNextRuns(
  id: string,
  count = 5,
  signal?: AbortSignal,
): Promise<{ triggers: TriggerNextRuns[] }> {
  return request<{ triggers: TriggerNextRuns[] }>(
    `/pipelines/${encodeURIComponent(id)}/next-runs`,
    { query: { count }, signal },
  )
}

export function pausePipeline(
  id: string,
  resumeAt?: string,
): Promise<PipelinePausedResult> {
  return request<PipelinePausedResult>(`/pipelines/${encodeURIComponent(id)}/pause`, {
    method: 'POST',
    body: resumeAt ? { resume_at: resumeAt } : {},
  })
}

export function resumePipeline(id: string): Promise<PipelinePausedResult> {
  return request<PipelinePausedResult>(`/pipelines/${encodeURIComponent(id)}/resume`, {
    method: 'POST',
  })
}

/** 批量暂停（resumeAt 可选统一恢复时间） */
export function batchPausePipelines(
  ids: string[],
  resumeAt?: string,
): Promise<{ updated: number; resume_at: string | null }> {
  return request<{ updated: number; resume_at: string | null }>(
    '/pipelines/batch-pause',
    { method: 'POST', body: { ids, ...(resumeAt ? { resume_at: resumeAt } : {}) } },
  )
}

/** 批量恢复调度 */
export function batchResumePipelines(ids: string[]): Promise<{ updated: number }> {
  return request<{ updated: number }>('/pipelines/batch-resume', {
    method: 'POST',
    body: { ids },
  })
}

export function disableTrigger(
  pipelineId: string,
  triggerId: string,
): Promise<TriggerDisabledResult> {
  return request<TriggerDisabledResult>(
    `/pipelines/${encodeURIComponent(pipelineId)}/triggers/${encodeURIComponent(triggerId)}/disable`,
    { method: 'POST' },
  )
}

export function enableTrigger(
  pipelineId: string,
  triggerId: string,
): Promise<TriggerDisabledResult> {
  return request<TriggerDisabledResult>(
    `/pipelines/${encodeURIComponent(pipelineId)}/triggers/${encodeURIComponent(triggerId)}/enable`,
    { method: 'POST' },
  )
}

export function getPipelineStats(
  id: string,
  days = 90,
  signal?: AbortSignal,
): Promise<PipelineStats> {
  return request<PipelineStats>(`/pipelines/${encodeURIComponent(id)}/stats`, {
    query: { days },
    signal,
  })
}

/* ---------------- Runs ---------------- */

export function getRuns(query: RunsQuery = {}, signal?: AbortSignal): Promise<RunsPage> {
  return request<RunsPage>('/runs', {
    query: {
      pipeline_id: query.pipeline_id,
      status: query.status,
      since_hours: query.since_hours,
      page: query.page,
      page_size: query.page_size,
    },
    signal,
  })
}

export function getRun(runId: number | string, signal?: AbortSignal): Promise<RunDetail> {
  return request<RunDetail>(`/runs/${encodeURIComponent(String(runId))}`, { signal })
}

/** 拉取全量 JSONL 日志（text/plain，逐行解析） */
export async function getRunLogs(
  runId: number | string,
  signal?: AbortSignal,
): Promise<LogLine[]> {
  const text = await request<string>(`/runs/${encodeURIComponent(String(runId))}/logs`, {
    signal,
  })
  return parseJsonl(text)
}

/** 获取任务输出数据 */
export function getTaskData(
  runId: number | string,
  taskId: string,
  signal?: AbortSignal,
): Promise<unknown> {
  return request<unknown>(
    `/runs/${encodeURIComponent(String(runId))}/data/${encodeURIComponent(taskId)}`,
    { signal },
  )
}

/** 重跑 / 断点续跑：服务端复用原 run 的参数快照（source_run_id 追溯） */
export function rerunRun(runId: number | string, options: { resume?: boolean } = {}): Promise<RerunResult> {
  return request<RerunResult>(`/runs/${encodeURIComponent(String(runId))}/rerun`, {
    method: 'POST',
    body: { resume: options.resume ?? false },
  })
}

/** 停止（kill）正在执行的 run：run 落 FAILED 终态，之后可重跑/断点续跑 */
export function killRun(runId: number | string): Promise<{ run_id: number; killed: boolean }> {
  return request(`/runs/${encodeURIComponent(String(runId))}/kill`, {
    method: 'POST',
  })
}

/** 解析 JSONL 文本（兼容空行/尾随换行/多行合并推送） */
export function parseJsonl(text: string): LogLine[] {
  const lines: LogLine[] = []
  for (const raw of text.split('\n')) {
    const line = raw.trim()
    if (!line) continue
    try {
      lines.push(JSON.parse(line) as LogLine)
    } catch {
      /* 跳过无法解析的残行 */
    }
  }
  return lines
}

/* ---------------- WS 实时日志流 ---------------- */

export interface LogStreamHandlers {
  onLine: (line: LogLine) => void
  onOpen?: () => void
  onClose?: (event: CloseEvent) => void
  onError?: (event: Event) => void
}

/**
 * 订阅运行日志 WebSocket 流（服务器逐行推送 JSONL）。
 * 返回取消函数；客户端消息仅作心跳保活。
 */
export function openLogStream(
  runId: number | string,
  handlers: LogStreamHandlers,
): () => void {
  const protocol = location.protocol === 'https:' ? 'wss' : 'ws'
  const ws = new WebSocket(`${protocol}://${location.host}${API_BASE}/ws/logs/${encodeURIComponent(String(runId))}`)

  const heartbeat = window.setInterval(() => {
    if (ws.readyState === WebSocket.OPEN) ws.send('ping')
  }, 25_000)

  ws.onmessage = (event: MessageEvent) => {
    if (typeof event.data !== 'string') return
    for (const line of parseJsonl(event.data)) handlers.onLine(line)
  }
  ws.onopen = () => handlers.onOpen?.()
  ws.onclose = (event) => {
    window.clearInterval(heartbeat)
    handlers.onClose?.(event)
  }
  ws.onerror = (event) => handlers.onError?.(event)

  return () => {
    window.clearInterval(heartbeat)
    if (ws.readyState === WebSocket.OPEN || ws.readyState === WebSocket.CONNECTING) {
      ws.close()
    }
  }
}

/* ---------------- UI Pipelines（界面定义的 SQL/存储过程任务） ---------------- */

export function getUiPipelines(signal?: AbortSignal): Promise<{ items: UiPipeline[] }> {
  return request<{ items: UiPipeline[] }>('/ui-pipelines', { signal })
}

/** 数据源名称列表（连接串/凭证不出配置文件） */
export interface UiDatasource {
  name: string
  /** 数据源类型：mssql（ODBC 路径）/ mysql / postgres（PEP 249 pip 驱动）/
   * sqlalchemy（通用方言路径，支持面由已安装方言包决定） */
  kind: 'mssql' | 'mysql' | 'postgres' | 'sqlalchemy'
  /** 驱动展示名：ODBC 驱动名 / PyMySQL / psycopg / URL 方言名（scheme） */
  driver: string | null
  /** 对照本机已装驱动；无法判断时为 null，前端不标注 */
  driver_installed: boolean | null
  /** pip 驱动缺失时的安装提示命令（mysql/postgres 专用，mssql 为 null） */
  install_hint: string | null
}

export function getUiDatasources(signal?: AbortSignal): Promise<{ datasources: UiDatasource[] }> {
  return request<{ datasources: UiDatasource[] }>('/ui-pipelines/datasources', { signal })
}

/** 数据源连通性测试结果（失败时 ok=false + error 详情，HTTP 仍为 200） */
export interface UiDatasourceTestResult {
  ok: boolean
  elapsed_ms: number
  error?: string
}

/** 测试数据源连通性：建立真实连接并执行 SELECT 1 */
export function testUiDatasource(name: string): Promise<UiDatasourceTestResult> {
  return request<UiDatasourceTestResult>(
    `/ui-pipelines/datasources/${encodeURIComponent(name)}/test`,
    { method: 'POST' },
  )
}

/** 预览时间变量渲染结果（不连数据库、不执行） */
export function previewUiSql(body: {
  task_type: 'sql' | 'procedure'
  sql_text: string
  params?: Record<string, unknown> | null
  var_overrides?: Record<string, string> | null
}): Promise<UiPreviewResult> {
  return request<UiPreviewResult>('/ui-pipelines/preview', { method: 'POST', body })
}

export function createUiPipeline(input: UiPipelineInput): Promise<UiPipeline> {
  return request<UiPipeline>('/ui-pipelines', { method: 'POST', body: input })
}

export function updateUiPipeline(id: string, input: UiPipelineInput): Promise<UiPipeline> {
  return request<UiPipeline>(`/ui-pipelines/${encodeURIComponent(id)}`, {
    method: 'PUT',
    body: input,
  })
}

export function deleteUiPipeline(id: string): Promise<{ deleted: string }> {
  return request<{ deleted: string }>(`/ui-pipelines/${encodeURIComponent(id)}`, {
    method: 'DELETE',
  })
}

/** 补数/回填：对日期区间逐日执行（每日覆盖 data_date 变量），串行后台执行 */
export function backfillUiPipeline(id: string, startDate: string, endDate: string): Promise<BackfillResult> {
  return request<BackfillResult>(`/ui-pipelines/${encodeURIComponent(id)}/backfill`, {
    method: 'POST',
    body: { start_date: startDate, end_date: endDate },
  })
}

/* ---------------- UI Task Tools（HTTP / Python 编辑期辅助） ---------------- */

/** GET /api/ui-pipelines/credentials 响应（摘要绝不含密文） */
export function getUiCredentials(
  signal?: AbortSignal,
): Promise<{ credentials: ApiCredential[] }> {
  return request<{ credentials: ApiCredential[] }>('/ui-pipelines/credentials', { signal })
}

/** 渲染预览（只渲染不执行）：http 出脱敏请求，python 出渲染后脚本 + syntax_ok */
export function renderUiTask(body: {
  task_type: 'http' | 'python'
  sql_text?: string
  request?: HttpRequestSpec | null
  credential?: string | null
  param_defs?: ParamDef[] | null
  var_overrides?: Record<string, string> | null
}): Promise<UiRenderResult> {
  return request<UiRenderResult>('/ui-pipelines/render', { method: 'POST', body })
}

/** 测试 HTTP 请求：真实发一次（失败也 200 + ok:false） */
export function testUiHttp(body: {
  request: HttpRequestSpec
  credential?: string | null
  param_defs?: ParamDef[] | null
  var_overrides?: Record<string, string> | null
}): Promise<UiHttpTestResult> {
  return request<UiHttpTestResult>('/ui-pipelines/http/test', { method: 'POST', body })
}

/** 测试 Python 脚本：真跑一次（线程池 + 超时早退） */
export function testUiPython(body: {
  script: string
  param_defs?: ParamDef[] | null
  var_overrides?: Record<string, string> | null
}): Promise<UiPythonTestResult> {
  return request<UiPythonTestResult>('/ui-pipelines/python/test', { method: 'POST', body })
}

/** 发送一条样例结果到企微机器人（联调 webhook 与正文版式；失败也 200 + ok:false） */
export function testUiNotify(body: {
  task_type: UiTaskType
  task_name?: string | null
  task_id?: string | null
  webhook: string
  format: UiNotifyFormat
  template?: string | null
  empty_policy: UiNotifyEmptyPolicy
  image_enabled?: boolean
}): Promise<UiNotifyTestResult> {
  return request<UiNotifyTestResult>('/ui-pipelines/notify/test', { method: 'POST', body })
}

/** 按用声明：从任务主体提取参数建议（AST / 正则，只解析不执行） */
export function extractUiParams(body: {
  task_type: UiTaskType
  sql_text?: string
  request?: HttpRequestSpec | null
  extra_texts?: string[] | null
}): Promise<UiParamExtractResult> {
  return request<UiParamExtractResult>('/ui-pipelines/params/extract', { method: 'POST', body })
}

/* ---------------- Dashboard ---------------- */

export function getDashboardSummary(signal?: AbortSignal): Promise<DashboardSummary> {
  return request<DashboardSummary>('/dashboard/summary', { signal })
}

/* ---------------- Schedule Exceptions（停机日历） ---------------- */

export function getScheduleExceptions(signal?: AbortSignal): Promise<{ items: ScheduleExceptionItem[] }> {
  return request<{ items: ScheduleExceptionItem[] }>('/schedule-exceptions', { signal })
}

export function createScheduleException(input: ScheduleExceptionInput): Promise<ScheduleExceptionItem> {
  return request<ScheduleExceptionItem>('/schedule-exceptions', { method: 'POST', body: input })
}

export function updateScheduleException(
  id: number,
  input: ScheduleExceptionInput,
): Promise<ScheduleExceptionItem> {
  return request<ScheduleExceptionItem>(`/schedule-exceptions/${encodeURIComponent(String(id))}`, {
    method: 'PUT',
    body: input,
  })
}

export function deleteScheduleException(id: number): Promise<{ deleted: number }> {
  return request<{ deleted: number }>(`/schedule-exceptions/${encodeURIComponent(String(id))}`, {
    method: 'DELETE',
  })
}


/* ---------------- Notifications ---------------- */

export function getNotificationRules(
  signal?: AbortSignal,
): Promise<NotificationRulesPage> {
  return request<NotificationRulesPage>('/notifications', { signal })
}

export function createNotificationRule(
  input: NotificationRuleInput,
): Promise<NotificationRule> {
  return request<NotificationRule>('/notifications', { method: 'POST', body: input })
}

export function updateNotificationRule(
  id: number,
  input: NotificationRuleInput,
): Promise<NotificationRule> {
  return request<NotificationRule>(`/notifications/${encodeURIComponent(String(id))}`, {
    method: 'PUT',
    body: input,
  })
}

/** source="yaml" 的规则后端返回 400 */
export function deleteNotificationRule(id: number): Promise<void> {
  return request<void>(`/notifications/${encodeURIComponent(String(id))}`, {
    method: 'DELETE',
  })
}

/* ---------------- Webhook 机器人注册表 ---------------- */

export function getWebhookRobots(signal?: AbortSignal): Promise<WebhookRobotsPage> {
  return request<WebhookRobotsPage>('/webhooks', { signal })
}

export function createWebhookRobot(input: WebhookRobotInput): Promise<WebhookRobot> {
  return request<WebhookRobot>('/webhooks', { method: 'POST', body: input })
}

export function updateWebhookRobot(id: number, input: WebhookRobotInput): Promise<WebhookRobot> {
  return request<WebhookRobot>(`/webhooks/${encodeURIComponent(String(id))}`, {
    method: 'PUT',
    body: input,
  })
}

export function deleteWebhookRobot(id: number): Promise<void> {
  return request<void>(`/webhooks/${encodeURIComponent(String(id))}`, { method: 'DELETE' })
}

/** 导入 webhooks.yaml 文本（群名 + token/URL），按名 upsert */
export function importWebhookRobots(yamlText: string): Promise<WebhookImportResult> {
  return request<WebhookImportResult>('/webhooks/import', {
    method: 'POST',
    body: { yaml: yamlText },
  })
}

/* ---------------- Health ---------------- */

export function getHealth(signal?: AbortSignal): Promise<HealthInfo> {
  return request<HealthInfo>('/health', { signal })
}

/* ---------------- System（数据管理） ---------------- */

export function getStorageStats(signal?: AbortSignal): Promise<StorageStats> {
  return request<StorageStats>('/system/storage', { signal })
}

export function cleanupNow(days?: number): Promise<CleanupResult> {
  return request<CleanupResult>('/system/cleanup', {
    method: 'POST',
    body: days === undefined ? {} : { days },
  })
}

export function getSystemSettings(signal?: AbortSignal): Promise<SystemSettings> {
  return request<SystemSettings>('/system/settings', { signal })
}

export function updateSystemSettings(body: SystemSettingsUpdate): Promise<SystemSettings> {
  return request<SystemSettings>('/system/settings', {
    method: 'PUT',
    body,
  })
}

/** 发送 SMTP 测试邮件（使用设置页已保存的配置） */
export function testSmtp(recipient: string): Promise<{ ok: boolean }> {
  return request<{ ok: boolean }>('/system/smtp/test', {
    method: 'POST',
    body: { recipient },
  })
}

/* ---------------- 导出便捷类型 ---------------- */

export type {
  Run,
  RunDetail,
  TaskRun,
  LogLine,
  DashboardSummary,
  PipelineDetail,
  PipelineListItem,
  NotificationRule,
  HealthInfo,
}
