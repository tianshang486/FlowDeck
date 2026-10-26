<script setup lang="ts">
/* ============================================================
   RunDetailView：运行详情（核心页）
   - 头部：pipeline 链接 / run_id / 大号状态徽标 / 耗时(等宽大字) /
     开始结束时间 / 触发来源徽标 / 输入参数折叠块
   - 失败：醒目错误块（danger 边框 + 可展开完整 traceback）
   - 任务进度列表：点击展开任务输出数据（404 → 无输出）
   - 日志终端：全量渲染 + WS 实时追加 + 2s 轮询状态，终态收尾刷新
   - 重跑/断点续跑：服务端复用原 run 参数快照（source_run_id 追溯），
     确认弹窗展示原 run 上下文 + 写库风险警示
   ============================================================ */
import { computed, onBeforeUnmount, onMounted, ref, watch } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import { useI18n } from 'vue-i18n'
import { getRun, getPipeline, killRun, rerunRun } from '../api/client'
import type { PipelineDetail, RunDetail } from '../api/types'
import { useAppStore } from '../stores/app'
import { useToast } from '../components/Toast'
import { formatDateTime, formatDuration, statusText } from '../composables/format'
import Card from '../components/Card.vue'
import Empty from '../components/Empty.vue'
import StatusBadge from '../components/StatusBadge.vue'
import Btn from '../components/Btn.vue'
import Modal from '../components/Modal.vue'
import Spinner from '../components/Spinner.vue'
import PrettyJson from '../components/pipeline/PrettyJson.vue'
import TaskRunList from '../components/pipeline/TaskRunList.vue'
import LogsTerminal from '../components/pipeline/LogsTerminal.vue'

const route = useRoute()
const router = useRouter()
const appStore = useAppStore()
const toast = useToast()
const { t } = useI18n()

/* ---------------- 数据 ---------------- */

const runId = computed(() => Number(route.params.runId))
const run = ref<RunDetail | null>(null)
const pipeline = ref<PipelineDetail | null>(null)
const loading = ref(true)
const loadError = ref<string | null>(null)

const isLive = computed(
  () => run.value?.status === 'running' || run.value?.status === 'pending',
)

async function loadRun(): Promise<void> {
  loading.value = true
  loadError.value = null
  appStore.begin()
  try {
    run.value = await getRun(runId.value)
    try {
      pipeline.value = await getPipeline(run.value.pipeline_id)
    } catch {
      pipeline.value = null // pipeline 元数据缺失不影响 run 展示
    }
    errorExpanded.value = false
    paramsExpanded.value = false
  } catch (error) {
    run.value = null
    loadError.value = (error as Error).message || t('run.loadFailed')
  } finally {
    loading.value = false
    appStore.end()
  }
}

/* ---------------- 实时轮询（活跃 run） ---------------- */

const terminalRef = ref<InstanceType<typeof LogsTerminal> | null>(null)
let pollTimer: number | undefined
let tickTimer: number | undefined
const nowTick = ref(Date.now())

function startLive(): void {
  stopLive()
  // 2s 轮询 run 状态 + task_runs；终态 → 断轮询 + 终端全量补刷
  pollTimer = window.setInterval(async () => {
    try {
      const fresh = await getRun(runId.value)
      run.value = fresh
      if (!isLive.value) {
        stopLive()
        terminalRef.value?.refresh()
        toast.info(t('run.finishedToast', { id: runId.value, status: statusText(fresh.status) }))
      }
    } catch {
      /* 单次轮询失败忽略，等待下轮 */
    }
  }, 2_000)
  // 1s 心跳刷新运行中耗时
  tickTimer = window.setInterval(() => {
    nowTick.value = Date.now()
  }, 1_000)
}

function stopLive(): void {
  if (pollTimer !== undefined) {
    window.clearInterval(pollTimer)
    pollTimer = undefined
  }
  if (tickTimer !== undefined) {
    window.clearInterval(tickTimer)
    tickTimer = undefined
  }
}

/** 耗时：终态用后端 duration，运行中用 start_time 实时推算 */
const elapsedSeconds = computed<number | null>(() => {
  const current = run.value
  if (!current) return null
  if (current.duration !== null && current.duration !== undefined) return current.duration
  const start = new Date(current.start_time).getTime()
  if (Number.isNaN(start)) return null
  const end = current.end_time ? new Date(current.end_time).getTime() : nowTick.value
  return (end - start) / 1000
})

/* ---------------- 路由参数变化（重新运行跳新 run 复用组件） ---------------- */

async function onRunIdChange(): Promise<void> {
  stopLive()
  await loadRun()
  if (isLive.value) startLive()
}

watch(runId, () => {
  void onRunIdChange()
})

onMounted(async () => {
  await loadRun()
  if (isLive.value) startLive()
})

onBeforeUnmount(stopLive)

/* ---------------- 错误块 ---------------- */

const errorExpanded = ref(false)

function errorBrief(error: string): string {
  const lines = error.trim().split('\n')
  return lines[lines.length - 1] ?? error
}

/* ---------------- 输入参数折叠 ---------------- */

const paramsExpanded = ref(false)

const inputParams = computed<Record<string, unknown> | null>(() => {
  const raw = run.value?.input_params
  if (raw === null || raw === undefined) return null
  if (typeof raw === 'string') {
    try {
      const parsed = JSON.parse(raw)
      return parsed && typeof parsed === 'object' ? (parsed as Record<string, unknown>) : null
    } catch {
      return null
    }
  }
  return raw
})

/* ---------------- 触发来源 ---------------- */

function reasonText(reason: string | null): string {
  if (reason === 'scheduled') return t('run.reasonScheduled')
  if (reason === 'api') return t('run.reasonApi')
  if (reason === 'backfill') return t('run.reasonBackfill')
  if (reason === 'rerun') return t('run.reasonRerun')
  return reason ?? '—'
}

/* ---------------- 重跑 / 断点续跑 ---------------- */

const rerunBusy = ref(false)
const rerunModalOpen = ref(false)
const rerunMode = ref<'full' | 'resume'>('full')

/** 原运行中首个失败（非成功）任务：断点续跑的起点 */
const firstFailedTaskRun = computed(() => {
  const list = run.value?.task_runs ?? []
  return list.find((tr) => tr.status !== 'succeeded') ?? null
})

/** 断点续跑仅在多任务 pipeline 且存在失败任务时有意义 */
const canResume = computed(
  () => (run.value?.task_runs.length ?? 0) > 1 && firstFailedTaskRun.value !== null,
)

function openRerunModal(mode: 'full' | 'resume'): void {
  rerunMode.value = mode
  rerunModalOpen.value = true
}

async function confirmRerun(): Promise<void> {
  const current = run.value
  if (!current) return
  rerunBusy.value = true
  try {
    const result = await rerunRun(current.id, { resume: rerunMode.value === 'resume' })
    toast.success(t('run.rerunTriggered', { id: result.run_id }))
    rerunModalOpen.value = false
    void router.push(`/runs/${result.run_id}`)
  } catch (error) {
    toast.error((error as Error).message || t('run.rerunFailed'))
  } finally {
    rerunBusy.value = false
  }
}

/* ---------------- 停止运行中 run（kill） ---------------- */

const killing = ref(false)

async function stopRun(): Promise<void> {
  const current = run.value
  if (!current) return
  if (!window.confirm(t('run.stopConfirm', { id: current.id }))) return
  killing.value = true
  try {
    await killRun(current.id)
    toast.success(t('run.stopRequested', { id: current.id }))
    // run 落终态需要片刻，稍等后刷新
    await new Promise((resolve) => setTimeout(resolve, 600))
    await loadRun()
  } catch (error) {
    toast.error((error as Error).message || t('run.stopFailed'))
  } finally {
    killing.value = false
  }
}
</script>

<template>
  <div class="run-page">
    <!-- 返回链路 -->
    <div class="crumbs">
      <RouterLink class="crumb-link" :to="`/pipelines/${run?.pipeline_id ?? ''}`">
        <svg viewBox="0 0 16 16" fill="none" aria-hidden="true">
          <path d="M10 3 L5 8 L10 13" stroke="currentColor" stroke-width="1.6" stroke-linecap="round" stroke-linejoin="round" />
        </svg>
        {{ pipeline?.name ?? run?.pipeline_id ?? t('pipelines.title') }}
      </RouterLink>
      <span class="crumb-sep">/</span>
      <span class="crumb-current">{{ t('run.title') }}</span>
    </div>

    <!-- 加载 / 错误 -->
    <div v-if="loading" class="page-loading"><Spinner :size="16" /> {{ t('run.loadingDetail') }}</div>
    <Card v-else-if="loadError || !run" :padded="false">
      <Empty :title="t('run.loadFailedTitle')" :description="loadError ?? t('run.notFound')">
        <Btn size="sm" @click="loadRun">{{ t('common.retry') }}</Btn>
      </Empty>
    </Card>

    <template v-else>
      <!-- ======== 头部状态卡 ======== -->
      <Card :padded="false" class="head-card">
        <div class="head">
          <div class="head__main">
            <div class="head__id-row">
              <span class="head__run-id" :title="t('run.runIdTitle')">#{{ run.id }}</span>
              <StatusBadge :status="run.status" class="head__status" />
              <span
                class="head__reason"
                :class="run.reason === 'api' ? 'head__reason--api' : 'head__reason--scheduled'"
              >
                {{ reasonText(run.reason) }}
              </span>
            </div>
            <p v-if="pipeline?.description" class="head__desc">{{ pipeline.description }}</p>
          </div>

          <div class="head__right">
            <div class="head__elapsed">
              <span class="head__elapsed-label">{{ t('common.duration') }}</span>
              <span class="head__elapsed-value">
                {{ formatDuration(elapsedSeconds) }}
                <span v-if="isLive" class="head__elapsed-live">LIVE</span>
              </span>
            </div>
            <div class="head__actions">
              <Btn
                v-if="run?.status === 'running'"
                size="sm"
                variant="danger"
                :loading="killing"
                @click="stopRun"
              >
                {{ t('run.stop') }}
              </Btn>
              <Btn v-if="canResume" size="sm" :loading="rerunBusy" @click="openRerunModal('resume')">
                {{ t('run.resume') }}
              </Btn>
              <Btn size="sm" variant="primary" :loading="rerunBusy" @click="openRerunModal('full')">{{ t('run.rerun') }}</Btn>
            </div>
          </div>
        </div>

        <!-- 元信息行 -->
        <div class="head__meta">
          <div class="meta-cell">
            <span class="meta-cell__label">{{ t('common.startTime') }}</span>
            <span class="meta-cell__value">{{ formatDateTime(run.start_time) }}</span>
          </div>
          <div class="meta-cell">
            <span class="meta-cell__label">{{ t('run.endTime') }}</span>
            <span class="meta-cell__value">{{ run.end_time ? formatDateTime(run.end_time) : '—' }}</span>
          </div>
          <div class="meta-cell">
            <span class="meta-cell__label">{{ t('pipelines.colTriggers') }}</span>
            <span class="meta-cell__value">
              {{ run.trigger_id ? (run.trigger_id === '_manual' ? t('common.manual') : run.trigger_id) : '—' }}
            </span>
          </div>
          <div class="meta-cell">
            <span class="meta-cell__label">{{ t('pipelines.colPipeline') }}</span>
            <code class="meta-cell__value meta-cell__value--mono">{{ run.pipeline_id }}</code>
          </div>
          <div v-if="run.source_run_id" class="meta-cell">
            <span class="meta-cell__label">{{ t('run.sourceRunId') }}</span>
            <RouterLink class="meta-cell__link" :to="`/runs/${run.source_run_id}`">
              #{{ run.source_run_id }}
            </RouterLink>
          </div>
        </div>

        <!-- 输入参数折叠块 -->
        <div v-if="inputParams" class="params">
          <button type="button" class="params__toggle" :class="{ 'params__toggle--open': paramsExpanded }" @click="paramsExpanded = !paramsExpanded">
            <svg viewBox="0 0 12 12" fill="none" aria-hidden="true">
              <path d="M4 2.5 L8 6 L4 9.5" stroke="currentColor" stroke-width="1.5" stroke-linecap="round" stroke-linejoin="round" />
            </svg>
            {{ t('run.inputParams') }}
          </button>
          <div v-if="paramsExpanded" class="params__body">
            <PrettyJson :value="inputParams" max-height="220px" />
          </div>
        </div>
      </Card>

      <!-- ======== 失败错误块 ======== -->
      <div v-if="run.status === 'failed' && run.error" class="error-block">
        <div class="error-block__head">
          <span class="error-block__label">
            <svg viewBox="0 0 16 16" fill="none" aria-hidden="true">
              <path d="M8 2 L14.5 13.5 H1.5 Z" stroke="currentColor" stroke-width="1.5" stroke-linejoin="round" />
              <path d="M8 6.5 V9.5 M8 11.4 V11.6" stroke="currentColor" stroke-width="1.6" stroke-linecap="round" />
            </svg>
            {{ t('run.failedLabel') }}
          </span>
          <code class="error-block__brief">{{ errorBrief(run.error) }}</code>
          <button
            v-if="run.error.includes('\n')"
            type="button"
            class="error-block__expand"
            @click="errorExpanded = !errorExpanded"
          >
            {{ errorExpanded ? t('run.hideTraceback') : t('run.showTraceback') }}
          </button>
        </div>
        <pre v-if="errorExpanded" class="error-block__trace"><code>{{ run.error }}</code></pre>
      </div>

      <!-- ======== 任务进度 + 日志终端 ======== -->
      <Card :title="t('run.tasksTitle')" :subtitle="t('run.tasksSubtitle', { n: run.task_runs.length })" :padded="false" class="tasks-card">
        <TaskRunList
          v-if="run.task_runs.length"
          :run-id="run.id"
          :task-runs="run.task_runs"
          :tasks="pipeline?.tasks ?? []"
        />
        <Empty v-else :title="t('run.noTasksTitle')" :description="t('run.noTasksDesc')" />
      </Card>

      <LogsTerminal
        :key="runId"
        ref="terminalRef"
        :run-id="runId"
        :active="isLive"
        class="terminal"
      />

      <!-- ======== 重跑 / 断点续跑确认弹窗（写库风险警示） ======== -->
      <Modal :open="rerunModalOpen" :title="rerunMode === 'resume' ? t('run.resumeModalTitle') : t('run.rerunModalTitle')" @close="rerunModalOpen = false">
        <div class="rerun-modal">
          <p class="rerun-modal__warn">
            <svg viewBox="0 0 16 16" fill="none" aria-hidden="true">
              <path d="M8 2 L14.5 13.5 H1.5 Z" stroke="currentColor" stroke-width="1.5" stroke-linejoin="round" />
              <path d="M8 6.5 V9.5 M8 11.4 V11.6" stroke="currentColor" stroke-width="1.6" stroke-linecap="round" />
            </svg>
            {{ t('run.rerunRiskWarn') }}
          </p>
          <div class="rerun-modal__ctx">
            <div class="rerun-modal__row">
              <span class="rerun-modal__label">{{ t('pipelines.colPipeline') }}</span>
              <code>{{ run.pipeline_id }}</code>
            </div>
            <div class="rerun-modal__row">
              <span class="rerun-modal__label">{{ t('common.startTime') }}</span>
              <span>{{ formatDateTime(run.start_time) }}</span>
            </div>
            <div class="rerun-modal__row">
              <span class="rerun-modal__label">{{ t('run.inputParams') }}</span>
              <span>{{ inputParams ? JSON.stringify(inputParams) : t('common.manual') }}</span>
            </div>
            <div v-if="rerunMode === 'resume' && firstFailedTaskRun" class="rerun-modal__row">
              <span class="rerun-modal__label">{{ t('run.resumeFromLabel') }}</span>
              <code>{{ firstFailedTaskRun.task_id }}</code>
            </div>
          </div>
          <p class="rerun-modal__hint">{{ rerunMode === 'resume' ? t('run.resumeHint') : t('run.rerunHint') }}</p>
        </div>
        <template #footer>
          <Btn size="sm" @click="rerunModalOpen = false">{{ t('common.cancel') }}</Btn>
          <Btn size="sm" variant="danger" :loading="rerunBusy" @click="confirmRerun">
            {{ rerunMode === 'resume' ? t('run.confirmResume') : t('run.confirmRerun') }}
          </Btn>
        </template>
      </Modal>
    </template>
  </div>
</template>

<style scoped>
.run-page {
  display: flex;
  flex-direction: column;
  gap: 14px;
  /* 让日志终端占满剩余视口高度 */
  min-height: calc(100vh - var(--topbar-height) - 96px);
}

/* ---------------- 面包屑 ---------------- */
.crumbs {
  display: flex;
  align-items: center;
  gap: 8px;
  font-size: 12.5px;
}

.crumb-link {
  display: inline-flex;
  align-items: center;
  gap: 6px;
  color: var(--text-muted);
  transition: color var(--transition-fast);
}

.crumb-link:hover {
  color: var(--accent);
}

.crumb-link svg {
  width: 13px;
  height: 13px;
}

.crumb-sep {
  color: var(--text-faint);
}

.crumb-current {
  color: var(--text-faint);
}

/* page-loading 在 styles/shared.css */

/* ---------------- 头部卡 ---------------- */
.head-card {
  flex: none;
}

.head {
  display: flex;
  align-items: flex-start;
  justify-content: space-between;
  gap: 18px;
  padding: 18px 20px 14px;
}

.head__main {
  min-width: 0;
}

.head__id-row {
  display: flex;
  align-items: center;
  gap: 12px;
  flex-wrap: wrap;
}

.head__run-id {
  font-family: var(--font-mono);
  font-size: 24px;
  font-weight: 700;
  color: var(--accent);
  letter-spacing: 0.02em;
  line-height: 1;
}

/* 大号状态徽标（穿透放大 StatusBadge） */
.head__status :deep(.status-badge) {
  font-size: 14px;
  padding: 3px 13px 3px 10px;
}

.head__status :deep(.status-badge__dot) {
  width: 9px;
  height: 9px;
}

.head__reason {
  display: inline-flex;
  align-items: center;
  padding: 2px 10px;
  border-radius: var(--radius-pill);
  font-size: 12px;
}

.head__reason--scheduled {
  color: var(--info);
  background: var(--info-soft);
  border: 1px solid rgba(56, 209, 230, 0.28);
}

.head__reason--api {
  color: var(--warning);
  background: var(--warning-soft);
  border: 1px solid var(--accent-line);
}

.head__desc {
  margin-top: 8px;
  font-size: 12.5px;
  color: var(--text-muted);
  max-width: 560px;
}

.head__right {
  flex: none;
  display: flex;
  flex-direction: column;
  align-items: flex-end;
  gap: 12px;
}

.head__actions {
  display: flex;
  gap: 8px;
}

.head__elapsed {
  display: flex;
  flex-direction: column;
  align-items: flex-end;
  gap: 2px;
}

.head__elapsed-label {
  font-size: 11px;
  letter-spacing: 0.14em;
  color: var(--text-faint);
}

.head__elapsed-value {
  font-family: var(--font-mono);
  font-size: 27px;
  font-weight: 700;
  color: var(--text-strong);
  font-variant-numeric: tabular-nums;
  line-height: 1;
  display: inline-flex;
  align-items: baseline;
  gap: 8px;
}

.head__elapsed-live {
  font-family: var(--font-display);
  font-size: 10px;
  letter-spacing: 0.22em;
  color: var(--warning);
  animation: live-blink 1.4s ease-in-out infinite;
}

@keyframes live-blink {
  0%,
  100% {
    opacity: 0.35;
  }
  50% {
    opacity: 1;
  }
}

/* 元信息 */
.head__meta {
  display: grid;
  grid-template-columns: repeat(auto-fit, minmax(150px, 1fr));
  gap: 0;
  border-top: 1px solid var(--border);
}

.meta-cell {
  display: flex;
  flex-direction: column;
  gap: 2px;
  padding: 10px 20px;
  border-right: 1px solid var(--border);
}

.meta-cell:last-child {
  border-right: none;
}

.meta-cell__label {
  font-size: 11px;
  letter-spacing: 0.12em;
  color: var(--text-faint);
}

.meta-cell__value {
  font-family: var(--font-mono);
  font-size: 12.5px;
  color: var(--text);
  font-variant-numeric: tabular-nums;
  white-space: nowrap;
  overflow: hidden;
  text-overflow: ellipsis;
}

.meta-cell__value--mono {
  color: var(--info);
}

.meta-cell__link {
  color: var(--info);
  text-decoration: none;
}

.meta-cell__link:hover {
  text-decoration: underline;
}

/* ---------------- 重跑确认弹窗 ---------------- */
.rerun-modal {
  display: flex;
  flex-direction: column;
  gap: 12px;
}

.rerun-modal__warn {
  display: flex;
  align-items: flex-start;
  gap: 8px;
  padding: 10px 12px;
  border: 1px solid rgba(240, 85, 77, 0.4);
  border-radius: var(--radius-sm);
  background: var(--danger-soft);
  color: var(--danger);
  font-size: 12.5px;
  line-height: 1.55;
}

.rerun-modal__warn svg {
  flex: none;
  width: 15px;
  height: 15px;
  margin-top: 2px;
}

.rerun-modal__ctx {
  display: flex;
  flex-direction: column;
  gap: 6px;
  border: 1px solid var(--border);
  border-radius: var(--radius-sm);
  padding: 10px 12px;
  background: var(--surface-2);
}

.rerun-modal__row {
  display: flex;
  gap: 10px;
  font-size: 12.5px;
  min-width: 0;
}

.rerun-modal__label {
  flex: none;
  width: 72px;
  color: var(--text-faint);
}

.rerun-modal__row code,
.rerun-modal__row span:last-child {
  font-family: var(--font-mono);
  color: var(--text);
  word-break: break-all;
}

.rerun-modal__hint {
  font-size: 12px;
  color: var(--text-muted);
  line-height: 1.6;
}

/* 输入参数折叠 */
.params {
  border-top: 1px solid var(--border);
  padding: 10px 20px 14px;
}

.params__toggle {
  display: inline-flex;
  align-items: center;
  gap: 6px;
  padding: 2px 0;
  border: none;
  background: none;
  color: var(--text-muted);
  font-size: 12.5px;
  cursor: pointer;
  transition: color var(--transition-fast);
}

.params__toggle:hover {
  color: var(--accent);
}

.params__toggle svg {
  width: 11px;
  height: 11px;
  transition: transform var(--transition-base);
}

.params__toggle--open svg {
  transform: rotate(90deg);
}

.params__body {
  margin-top: 10px;
}

/* ---------------- 错误块 ---------------- */
.error-block {
  flex: none;
  border: 1px solid rgba(240, 85, 77, 0.45);
  border-radius: var(--radius-lg);
  background: var(--danger-soft);
  box-shadow: inset 0 0 24px rgba(240, 85, 77, 0.08);
  padding: 14px 18px;
}

.error-block__head {
  display: flex;
  align-items: center;
  gap: 12px;
  flex-wrap: wrap;
}

.error-block__label {
  display: inline-flex;
  align-items: center;
  gap: 7px;
  font-family: var(--font-display);
  font-size: 13.5px;
  font-weight: 600;
  color: var(--danger);
  letter-spacing: 0.03em;
}

.error-block__label svg {
  width: 15px;
  height: 15px;
}

.error-block__brief {
  flex: 1;
  min-width: 200px;
  font-size: 12.5px;
  color: var(--danger);
  background: rgba(4, 7, 12, 0.35);
  border: 1px solid rgba(240, 85, 77, 0.28);
  border-radius: var(--radius-xs);
  padding: 2px 9px;
  white-space: nowrap;
  overflow: hidden;
  text-overflow: ellipsis;
}

.error-block__expand {
  flex: none;
  padding: 3px 10px;
  border: 1px solid rgba(240, 85, 77, 0.4);
  border-radius: var(--radius-sm);
  background: none;
  color: var(--danger);
  font-size: 12px;
  cursor: pointer;
  transition: var(--transition-fast);
}

.error-block__expand:hover {
  background: rgba(240, 85, 77, 0.12);
}

.error-block__trace {
  margin: 12px 0 0;
  max-height: 320px;
  overflow: auto;
  background: rgba(4, 7, 12, 0.45);
  border-color: rgba(240, 85, 77, 0.28);
  color: var(--danger);
  font-size: 12px;
  line-height: 1.6;
  white-space: pre;
}

/* ---------------- 任务卡 + 终端 ---------------- */
.tasks-card {
  flex: none;
}

.terminal {
  flex: 1;
  min-height: 340px;
}
</style>
