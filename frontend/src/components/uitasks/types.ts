/* ============================================================
   HTTP / Python 任务编辑页的共享表单状态类型
   （视图与 components/uitasks/* 之间传递 reactive 对象）
   ============================================================ */

import type {
  HttpRequestSpec,
  ParamDef,
  UiNotifyEmptyPolicy,
  UiNotifyFormat,
  UiTaskType,
} from '../../api/types'

/** 调度类型：仅手动 / cron 多时刻 / 固定间隔 / 一次性 */
export type SchedType = 'none' | 'cron' | 'interval' | 'date'

/** 按用声明素材：父组件按当前表单内容组装（python=脚本 / http=请求规格） */
export interface ExtractPayload {
  task_type: UiTaskType
  sql_text: string
  request: HttpRequestSpec | null
  extra_texts: string[]
}

/** 结果直发通知配置（SQL 弹窗与 Python 编辑页共用 NotifySettings） */
export interface NotifyState {
  /** 执行成功后把结果直发企业微信机器人（企业微信「群机器人」webhook） */
  notifyEnabled: boolean
  notifyWebhook: string
  notifyFormat: UiNotifyFormat
  /** 通知正文模板（空 = 内置标准版式；支持 ${占位符}） */
  notifyTemplate: string
  notifyEmptyPolicy: UiNotifyEmptyPolicy
  /** 表格类结果转图片发送（企微 markdown 不支持表格）；默认开启 */
  notifyImageEnabled: boolean
}

/** 任务元信息 + 调度 + 动态参数（与任务类型无关的公共区块） */
export interface EditorMetaState extends NotifyState {
  id: string
  name: string
  description: string
  schedType: SchedType
  cron: string
  /** 固定间隔各段（null = 未填；组装 schedule 时跳过空与 0） */
  intervalWeeks: number | null
  intervalDays: number | null
  intervalHours: number | null
  intervalMinutes: number | null
  intervalSeconds: number | null
  runAt: string | null
  timeout: number | null
  retries: number | null
  retry_delay: number | null
  /** 并发策略：parallel=允许并行；skip=上次未结束跳过本次（默认）；cancel_previous=取消旧运行 */
  concurrency: 'parallel' | 'skip' | 'cancel_previous'
  enabled: boolean
  paramDefs: ParamDef[]
}
