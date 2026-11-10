/* ============================================================
   FlowDeck API 类型契约（与后端字段名一字不差）
   ============================================================ */

/** 运行状态 */
export type RunStatus = 'pending' | 'running' | 'succeeded' | 'failed' | 'skipped'

/* ---------------- Pipelines ---------------- */

/** 触发器摘要（列表/详情共用） */
export interface TriggerInfo {
  id: string
  name: string
  paused: boolean
  disabled: boolean
  schedule_desc: string
  next_run_time: string | null
}

/** 最近一次运行摘要（pipeline 列表内嵌） */
export interface PipelineLastRun {
  id: number
  status: RunStatus
  start_time: string
  duration: number | null
  reason: string | null
}

/** GET /api/pipelines 列表项 */
export interface PipelineListItem {
  id: string
  name: string
  description: string
  task_count: number
  has_params: boolean
  timeout_seconds: number | null
  paused: boolean
  /** 定时自动恢复时间（暂停至）；null = 一直暂停或未暂停 */
  resume_at: string | null
  triggers: TriggerInfo[]
  last_run: PipelineLastRun | null
  next_run_time: string | null
}

/** GET /api/pipelines/{id} 任务项 */
export interface PipelineTask {
  id: string
  name: string
  description: string | null
}

/** GET /api/pipelines/{id} 详情 = 列表项 + tasks + params_schema */
export interface PipelineDetail extends PipelineListItem {
  tasks: PipelineTask[]
  params_schema: Record<string, unknown> | null
}

/** POST /api/pipelines/{id}/run 响应 */
export interface RunPipelineResult {
  run_id: number
}

/** GET /api/pipelines/{id}/next-runs 触发器未来运行时间 */
export interface TriggerNextRuns {
  trigger_id: string
  name: string
  paused: boolean
  disabled: boolean
  next_runs: string[]
}

/** GET /api/pipelines/{id}/stats 按日聚合 */
export interface PipelineDailyStat {
  date: string
  total: number
  succeeded: number
  failed: number
  skipped: number
  avg_duration: number | null
}

/** GET /api/pipelines/{id}/stats 最近 run 摘要 */
export interface PipelineRunStat {
  id: number
  start_time: string
  duration: number | null
  status: RunStatus
}

export interface PipelineStats {
  daily: PipelineDailyStat[]
  runs: PipelineRunStat[]
}

/** POST /api/pipelines/{id}/pause|resume 响应 */
export interface PipelinePausedResult {
  paused: boolean
  resume_at: string | null
}

/** POST /api/pipelines/{id}/triggers/{trigger_id}/disable|enable 响应 */
export interface TriggerDisabledResult {
  disabled: boolean
}

/** POST /api/pipelines/{id}/run 请求体 */
export interface RunPipelineInput {
  params: Record<string, unknown> | null
}

/* ---------------- Runs ---------------- */

/**
 * 运行记录。
 * 注：列表接口实际不返回 input_params（此处标可选兼容）；
 * 详情接口的 input_params 为后端 JSON 解析后的对象（契约标注 str|null）。
 */
export interface Run {
  id: number
  pipeline_id: string
  trigger_id: string | null
  status: RunStatus
  start_time: string
  end_time: string | null
  duration: number | null
  reason: string | null
  /** 重跑/断点续跑来源 run id（非重跑运行时为 null/缺省） */
  source_run_id?: number | null
  input_params?: Record<string, unknown> | string | null
  error: string | null
  /** 最近报错页补充字段（仅 status=failed 的列表项返回） */
  failed_task_id?: string | null
  failed_task_error?: string | null
  rerun_count?: number
}

/** 任务级运行记录（详情内嵌） */
export interface TaskRun {
  id: number
  run_id?: number // 契约含此字段；当前后端序列化未返回，标可选兼容
  task_id: string
  status: RunStatus
  start_time: string
  end_time: string | null
  duration: number | null
  error: string | null
}

/** GET /api/runs/{run_id} 详情 = Run + task_runs */
export interface RunDetail extends Run {
  input_params: Record<string, unknown> | string | null
  task_runs: TaskRun[]
}

/** GET /api/runs 查询参数 */
export interface RunsQuery {
  pipeline_id?: string
  status?: RunStatus
  /** 相对当前时间的窗口（小时），如 24 / 168（7 天） */
  since_hours?: number
  page?: number
  page_size?: number
}

export interface RunsPage {
  items: Run[]
  total: number
}

/* ---------------- UI Pipelines（界面定义的 SQL/存储过程/HTTP/Python 任务） ---------------- */

export type UiTaskType = 'sql' | 'procedure' | 'http' | 'python'

/** 结果直发通知的消息格式：auto = 结构化结果用 markdown、其余 text */
export type UiNotifyFormat = 'auto' | 'markdown' | 'text'

/** 结果为空时的策略：ignore = 不发送；warn = 发送空结果告警 */
export type UiNotifyEmptyPolicy = 'ignore' | 'warn'

/** GET /api/ui-pipelines 条目（含 registered 运行态标记） */
export interface UiPipeline {
  id: string
  name: string
  description: string | null
  task_type: UiTaskType
  /** 任务主体文本：sql=T-SQL、procedure=过程名、python=脚本源码、http=空串 */
  sql_text: string
  params: Record<string, unknown> | null
  datasource: string
  /** HTTP 任务的凭证名（NULL = 无认证；只存名字，密钥不落库） */
  credential: string | null
  /** HTTP 请求规格（仅 http 类型；见 HttpRequestSpec） */
  request: HttpRequestSpec | null
  /** 声明式动态参数定义（四类任务共用） */
  param_defs: ParamDef[] | null
  cron: string | null
  schedule: Record<string, unknown> | null
  timeout_seconds: number | null
  retries: number
  retry_delay: number
  /** 并发策略：parallel / skip（默认）/ cancel_previous */
  concurrency: string | null
  enabled: boolean
  /** 执行成功后把结果直发企业微信机器人 */
  notify_enabled: boolean
  notify_webhook: string
  notify_format: UiNotifyFormat
  /** 通知正文模板（空 = 内置标准版式；支持 ${占位符}） */
  notify_template: string
  notify_empty_policy: UiNotifyEmptyPolicy
  /** 表格类结果转图片发送（默认开启） */
  notify_image_enabled: boolean
  updated_at: string
  registered: boolean
}

/** POST/PUT /api/ui-pipelines 输入（创建需 id，更新无需） */
export interface UiPipelineInput {
  id?: string
  name: string
  description?: string | null
  task_type: UiTaskType
  sql_text: string
  params?: Record<string, unknown> | null
  datasource: string
  credential?: string | null
  request?: HttpRequestSpec | null
  param_defs?: ParamDef[] | null
  cron?: string | null
  schedule?: Record<string, unknown> | null
  timeout_seconds?: number | null
  retries?: number
  retry_delay?: number
  concurrency?: string | null
  enabled?: boolean
  notify_enabled?: boolean
  notify_webhook?: string | null
  notify_format?: UiNotifyFormat
  notify_template?: string | null
  notify_empty_policy?: UiNotifyEmptyPolicy
  notify_image_enabled?: boolean
}

/** POST /api/ui-pipelines/notify/test（发送一条样例结果到企微机器人） */
export interface UiNotifyTestResult {
  ok: boolean
  error: string | null
  /** 本次实际发送的所有消息体（图片 + 正文），便于界面排查版式 */
  payloads: Record<string, unknown>[]
  /** 当前服务端能否生成结果图片（Pillow + 中文字体） */
  image_supported: boolean
}

/* ---------------- HTTP 请求规格（request_json 的镜像） ---------------- */

/** 键值对条目（query / headers / form / multipart 共用） */
export interface HttpKVItem {
  key: string
  value: string
  enabled: boolean
  /** 标记为密钥：预览/输出里的值一律脱敏 */
  secret: boolean
}

export type HttpMethod = 'GET' | 'POST' | 'PUT' | 'PATCH' | 'DELETE' | 'HEAD' | 'OPTIONS'
export type HttpBodyMode = 'none' | 'json' | 'form' | 'multipart' | 'text'
export type HttpAuthType = 'none' | 'credential'
export type JsonCheckOp = 'exists' | 'equals' | 'not_equals' | 'contains' | 'regex' | 'gt' | 'lt'

export interface HttpAuthSpec {
  type: HttpAuthType
}

export interface HttpBodySpec {
  mode: HttpBodyMode
  /** json 模式的 JSON 文本（支持 ${变量}）；契约键名为 json */
  json: string
  form: HttpKVItem[]
  multipart: HttpKVItem[]
  text: string
  content_type: string | null
}

export interface HttpOptionsSpec {
  timeout_seconds: number
  verify_tls: boolean
  follow_redirects: boolean
  max_redirects: number
}

export interface JsonCheck {
  path: string
  op: JsonCheckOp
  value: string | null
  enabled: boolean
}

export interface HttpVerifySpec {
  /** 允许的状态码范围，如 "200-299" 或 "200,204" */
  status_codes: string
  json_checks: JsonCheck[]
}

export interface HttpResponseSpec {
  truncate_kb: number
  capture_headers: string[]
  store_body: 'json' | 'text' | 'none'
}

export interface HttpRequestSpec {
  version: number
  method: HttpMethod
  url: string
  query: HttpKVItem[]
  headers: HttpKVItem[]
  auth: HttpAuthSpec
  body: HttpBodySpec
  options: HttpOptionsSpec
  verify: HttpVerifySpec
  response: HttpResponseSpec
}

/** GET /api/ui-pipelines/credentials 条目（摘要绝不含密文） */
export interface ApiCredential {
  name: string
  type: 'basic' | 'bearer' | 'api_key' | 'oauth2_client_credentials'
  summary: string
  token_url?: string
}

/* ---------------- 动态参数定义（四类任务共用） ---------------- */

export interface ParamDef {
  name: string
  default: string | null
  required: boolean
  description: string
}

/* ---------------- 编辑期辅助端点结果 ---------------- */

/** POST /api/ui-pipelines/render 响应（http / python 二选一） */
export interface UiRenderResult {
  task_type: string
  /** http：脱敏后的请求预览 */
  request?: RenderedRequest
  /** python：渲染后脚本 */
  script?: string
  syntax_ok?: boolean
  error?: string | null
}

/** 按用声明：从任务主体提取出的单个参数建议 */
export interface ExtractedParam {
  name: string
  required: boolean
  default: string
  /** python 来源有行号；${var} 来源为 null */
  line: number | null
}

/** POST /api/ui-pipelines/params/extract 响应（提取建议，非事实源） */
export interface UiParamExtractResult {
  task_type: UiTaskType
  syntax_ok: boolean
  syntax_error: string | null
  /** python：脚本对 params 重新赋值 → 提取结果可能不完整 */
  reassigned: boolean
  params: ExtractedParam[]
  /** 无法静态识别的写法（动态键 / 非字面量默认值） */
  unresolved: string[]
}

/** 渲染后的请求（后端 RenderedRequest 镜像） */
export interface RenderedRequest {
  method: string
  url: string
  headers: Record<string, string>
  query: Record<string, string>
  body_mode: string
  body_text: string | null
  json_body: unknown
  form: [string, string][]
  multipart: [string, string][]
  content_type: string | null
  timeout_seconds: number
  verify_tls: boolean
  follow_redirects: boolean
  max_redirects: number
  auth_mode: string
}

/** HTTP 任务输出（落 storage 的结构） */
export interface HttpTaskOutput {
  request: {
    method: string
    url: string
    headers: Record<string, string>
    query: Record<string, string>
    body_preview: string | null
    auth: string | null
  }
  status_code: number
  elapsed_ms: number
  response_headers: Record<string, string>
  body: unknown
  body_bytes: number
  body_truncated: boolean
}

/** POST /api/ui-pipelines/http/test 响应（失败也 200 + ok:false） */
export interface UiHttpTestResult {
  ok: boolean
  elapsed_ms: number
  error: string | null
  preview: RenderedRequest | null
  status_code: number | null
  output: (HttpTaskOutput & { verify?: Record<string, unknown> }) | null
}

/** POST /api/ui-pipelines/python/test 响应（失败也 200 + ok:false） */
export interface UiPythonTestResult {
  ok: boolean
  elapsed_ms: number
  error: string | null
  result: unknown
  logs: string[]
  rendered_script: string | null
}

/** 通用调度配置（schedule 字段）：cron / interval / date 三型 */
export type ScheduleConfig =
  | { type: 'cron'; cron: string | string[] }
  | { type: 'interval' } & Record<string, number>
  | { type: 'date'; run_at: string }

/** GET /api/schedule-exceptions 条目（停机日历） */
export interface ScheduleExceptionItem {
  id: number
  start_date: string
  end_date: string
  reason: string
  scope: 'all' | 'selected'
  pipeline_ids: string[]
  created_at: string
}

/** POST/PUT /api/schedule-exceptions 输入 */
export interface ScheduleExceptionInput {
  start_date: string
  end_date: string
  reason: string
  scope: 'all' | 'selected'
  pipeline_ids?: string[]
}

/** POST /api/ui-pipelines/preview：时间变量渲染预览 */
export interface UiPreviewResult {
  script: string
  params: Record<string, unknown> | null
}

/** POST /api/ui-pipelines/{id}/backfill：补数回填结果 */
export interface BackfillResult {
  created: number
  dates: string[]
}

/** POST /api/runs/{run_id}/rerun：重跑/断点续跑结果 */
export interface RerunResult {
  run_id: number
  resume_from: string | null
}

/** JSONL 日志行（HTTP 与 WS 共用结构） */
export interface LogLine {
  timestamp: string
  level: string
  message: string
  pipeline: string | null
  task: string | null
  run_id: number
}

/* ---------------- Dashboard ---------------- */

/** 状态计数桶（today / week 共用） */
export interface RunCountBucket {
  total: number
  succeeded: number
  failed: number
  running: number
  skipped: number
}

/** 未来 24h 计划运行 */
export interface UpcomingRun {
  pipeline_id: string
  name: string
  trigger_id: string
  next_run_time: string
}

export interface DashboardSummary {
  today: RunCountBucket
  week: RunCountBucket
  recent_failed: Run[]
  upcoming: UpcomingRun[]
}

/* ---------------- Notifications ---------------- */

/** 通知规则（存 DB，即时生效；source 恒为 "ui"，仅为 API 兼容保留） */
export interface NotificationRule {
  id: number | null
  name: string
  events: string[]
  pipeline_pattern: string
  webhook_url: string
  template: string
  mentioned_list: string[]
  /** 投递渠道：webhook（默认）/ email（需设置页启用 SMTP） */
  channel: 'webhook' | 'email'
  /** email 渠道收件人列表 */
  recipients: string[]
  enabled: boolean
  source: string
}

/** POST /api/notifications 请求体 */
export interface NotificationRuleInput {
  name: string
  events: string[]
  pipeline_pattern: string
  webhook_url: string
  template: string
  mentioned_list: string[]
  channel?: 'webhook' | 'email'
  recipients?: string[]
  enabled: boolean
}

export interface NotificationRulesPage {
  rules: NotificationRule[]
}

/* ---------------- Webhook 机器人注册表 ---------------- */

/** 企业微信群机器人（逻辑名 → webhook 地址，供各处按名选择） */
export interface WebhookRobot {
  id: number
  name: string
  url: string
  note: string
}

/** POST /api/webhooks 与 PUT /api/webhooks/{id} 请求体 */
export interface WebhookRobotInput {
  name: string
  url: string
  note?: string
}

export interface WebhookRobotsPage {
  robots: WebhookRobot[]
}

/** POST /api/webhooks/import 返回：webhooks.yaml 导入结果 */
export interface WebhookImportResult {
  created: string[]
  updated: string[]
  skipped: string[]
  created_count: number
  updated_count: number
}

/* ---------------- Health ---------------- */

/** 服务器时区信息 */
export interface ServerTimezone {
  name: string
  /** 形如 "+0800" */
  utc_offset: string
}

export interface HealthInfo {
  status: string
  version: string
  server_timezone?: ServerTimezone | null
  /** 服务器实际 UTC 偏移与配置期望不符（时区漂移告警） */
  timezone_mismatch?: boolean
}

/* ---------------- System（数据管理） ---------------- */

/** 目录占用统计（字节 + 文件数） */
export interface DirStat {
  bytes: number
  files: number
}

/** GET /api/system/storage 响应 */
export interface StorageStats {
  storage_dir: string
  dirs: { logs: DirStat; data: DirStat; total: DirStat }
  db_runs: number
  expired_runs: number
  retention_days: number
  retention_enabled: boolean
}

/** POST /api/system/cleanup 响应 */
export interface CleanupResult {
  retention_days: number
  deleted_runs: number
  deleted_files: number
  disabled: boolean
}

/** Basic 认证当前状态（密码永不回显） */
export interface AuthSettingsInfo {
  enabled: boolean
  username: string | null
  has_password: boolean
  /** db = 设置页保存；yaml = 配置文件；none = 未启用 */
  source: 'db' | 'yaml' | 'none'
}

/** 启动级只读配置（仅展示，改需编辑配置文件并重启） */
export interface StartupConfig {
  /** 连接串已脱敏（密码段替换为 ***） */
  database_url: string
  storage_dir: string
  /** 是否信任 X-Forwarded-* 转发头（FLOWDECK_TRUST_PROXY_HEADERS） */
  trust_proxy_headers: boolean
}

/** GET/PUT /api/system/settings 响应 */
export interface SystemSettings {
  retention_days: number
  display_tz?: 'server' | 'utc' | 'browser'
  /** 时区校验期望偏移（+HH:MM / -HH:MM），空串 = 关闭检测 */
  expected_utc_offset: string
  /** CORS 允许来源（保存后需重启生效） */
  allowed_origins: string[]
  /** 通知链接站点基地址（手工覆盖；空串 = 未手工配置） */
  base_url: string
  /** 最近一次访问自动学到的站点 origin（空串 = 尚未学到） */
  learned_origin: string
  /** 当前生效地址：手工配置 > 自动推断 > 空串（相对路径） */
  effective_base_url: string
  /** 生效地址来源 */
  base_url_source: 'manual' | 'auto' | 'none'
  auth: AuthSettingsInfo
  /** SMTP 邮件配置状态（email 通知渠道的总开关，密码永不回显） */
  smtp: SmtpSettingsInfo
  startup_config: StartupConfig
}

/** SMTP 配置摘要（GET /settings 返回） */
export interface SmtpSettingsInfo {
  enabled: boolean
  host: string | null
  port: number | null
  security: 'ssl' | 'starttls' | 'none'
  username: string | null
  from_addr: string | null
  has_password: boolean
}

/** PUT /settings 的 smtp 字段（password 不传 = 沿用已存密码） */
export interface SmtpConfigUpdate {
  enabled: boolean
  host?: string
  port?: number | null
  security?: 'ssl' | 'starttls' | 'none'
  username?: string
  password?: string
  from_addr?: string
}

/** PUT /api/system/settings 请求体（全部可选，None = 不修改） */
export interface SystemSettingsUpdate {
  retention_days?: number
  display_tz?: 'server' | 'utc' | 'browser'
  expected_utc_offset?: string
  allowed_origins?: string[]
  /** 通知链接站点基地址（空串 = 清除配置） */
  base_url?: string
  auth?: { enabled: boolean; username?: string; password?: string }
  smtp?: SmtpConfigUpdate
}
