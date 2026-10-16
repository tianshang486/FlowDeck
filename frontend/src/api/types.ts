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
  input_params?: Record<string, unknown> | string | null
  error: string | null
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
  page?: number
  page_size?: number
}

export interface RunsPage {
  items: Run[]
  total: number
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

/** 通知规则（source: "yaml" 只读，"ui" 可改删） */
export interface NotificationRule {
  id: number | null
  name: string
  events: string[]
  pipeline_pattern: string
  webhook_url: string
  template: string
  mentioned_list: string[]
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
  enabled: boolean
}

export interface NotificationRulesPage {
  rules: NotificationRule[]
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

/** GET/PUT /api/system/settings 响应 */
export interface SystemSettings {
  retention_days: number
  display_tz?: 'server' | 'utc' | 'browser'
}
