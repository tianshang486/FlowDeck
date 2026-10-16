<script setup lang="ts">
/* ============================================================
   TaskRunList：运行的任务进度列表（RunDetail 用）
   - 每行：序号 / 任务名 / 状态徽标 / 耗时 / 错误摘要
   - 点击展开该任务输出数据（GET /runs/{id}/data/{task_id}，404 → 无输出）
   ============================================================ */
import { reactive } from 'vue'
import { useI18n } from 'vue-i18n'
import { getTaskData } from '../../api/client'
import type { PipelineTask, TaskRun } from '../../api/types'
import { formatDuration } from '../../composables/format'
import StatusBadge from '../StatusBadge.vue'
import Spinner from '../Spinner.vue'
import PrettyJson from './PrettyJson.vue'

interface OutputState {
  expanded: boolean
  loading: boolean
  error: string | null
  data: unknown
  hasData: boolean
}

const props = withDefaults(
  defineProps<{
    runId: number | string
    taskRuns: TaskRun[]
    tasks?: PipelineTask[]
  }>(),
  {
    taskRuns: () => [],
    tasks: () => [],
  },
)

const outputs = reactive<Record<string, OutputState>>({})

const { t } = useI18n()

function stateOf(taskRun: TaskRun): OutputState {
  let state = outputs[taskRun.task_id]
  if (!state) {
    state = { expanded: false, loading: false, error: null, data: null, hasData: false }
    outputs[taskRun.task_id] = state
  }
  return state
}

/** task_id → 任务定义（取名与描述） */
function taskDef(taskId: string): PipelineTask | undefined {
  return props.tasks.find((task) => task.id === taskId)
}

function displayName(taskRun: TaskRun): string {
  return taskDef(taskRun.task_id)?.name ?? taskRun.task_id
}

/** traceback 最后一行 = 错误摘要（如 "RuntimeError: xxx"） */
function errorBrief(error: string): string {
  const lines = error.trim().split('\n')
  return lines[lines.length - 1] ?? error
}

async function toggleOutput(taskRun: TaskRun): Promise<void> {
  const state = stateOf(taskRun)
  state.expanded = !state.expanded
  if (!state.expanded || state.loading) return
  // 每次展开都重新拉取（运行中的任务完成后才有输出）
  state.loading = true
  state.error = null
  try {
    state.data = await getTaskData(props.runId, taskRun.task_id)
    state.hasData = true
  } catch (error) {
    // 404 = 无输出（任务未产出/未执行/已失败）
    state.data = null
    state.hasData = false
    state.error = (error as { status?: number }).status === 404 ? null : (error as Error).message
  } finally {
    state.loading = false
  }
}
</script>

<template>
  <ol class="trs">
    <li
      v-for="(taskRun, index) in taskRuns"
      :key="taskRun.id"
      class="tr"
      :class="{ 'tr--open': stateOf(taskRun).expanded }"
    >
      <button type="button" class="tr__row" @click="toggleOutput(taskRun)">
        <span class="tr__index">{{ String(index + 1).padStart(2, '0') }}</span>
        <span class="tr__chevron" aria-hidden="true">
          <svg viewBox="0 0 12 12" fill="none">
            <path d="M4 2.5 L8 6 L4 9.5" stroke="currentColor" stroke-width="1.5" stroke-linecap="round" stroke-linejoin="round" />
          </svg>
        </span>
        <span class="tr__name-block">
          <span class="tr__name">{{ displayName(taskRun) }}</span>
          <code class="tr__id">{{ taskRun.task_id }}</code>
        </span>
        <span
          v-if="taskRun.error"
          class="tr__error"
          :title="taskRun.error"
        >{{ errorBrief(taskRun.error) }}</span>
        <span class="tr__tail">
          <span class="tr__duration">{{ formatDuration(taskRun.duration) }}</span>
          <StatusBadge :status="taskRun.status" />
        </span>
      </button>

      <!-- 展开区：任务输出数据 -->
      <div v-if="stateOf(taskRun).expanded" class="tr__panel">
        <div v-if="stateOf(taskRun).loading" class="tr__hint"><Spinner :size="12" /> {{ t('run.loadingOutput') }}</div>
        <p v-else-if="stateOf(taskRun).error" class="tr__hint tr__hint--error">{{ stateOf(taskRun).error }}</p>
        <template v-else-if="stateOf(taskRun).hasData">
          <p class="tr__panel-label">{{ t('run.outputLabel') }}</p>
          <PrettyJson :value="stateOf(taskRun).data" max-height="280px" />
        </template>
        <p v-else class="tr__hint">{{ t('run.noOutput') }}</p>
      </div>
    </li>
  </ol>
</template>

<style scoped>
.trs {
  display: flex;
  flex-direction: column;
}

.tr {
  border-bottom: 1px solid var(--border);
}

.tr:last-child {
  border-bottom: none;
}

.tr__row {
  display: flex;
  align-items: center;
  gap: 10px;
  width: 100%;
  padding: 11px 20px;
  border: none;
  background: none;
  cursor: pointer;
  text-align: left;
  transition: background var(--transition-fast);
}

.tr__row:hover {
  background: var(--surface-2);
}

.tr__index {
  flex: none;
  font-family: var(--font-mono);
  font-size: 11.5px;
  font-weight: 700;
  color: var(--accent);
  letter-spacing: 0.05em;
}

.tr__chevron {
  flex: none;
  width: 14px;
  height: 14px;
  color: var(--text-faint);
  transition: transform var(--transition-base), color var(--transition-fast);
}

.tr__chevron svg {
  width: 14px;
  height: 14px;
}

.tr__row:hover .tr__chevron {
  color: var(--accent);
}

.tr--open .tr__chevron {
  transform: rotate(90deg);
  color: var(--accent);
}

.tr__name-block {
  display: flex;
  align-items: baseline;
  gap: 10px;
  min-width: 0;
  flex-shrink: 1;
}

.tr__name {
  font-family: var(--font-display);
  font-size: 13.5px;
  font-weight: 600;
  color: var(--text-strong);
  white-space: nowrap;
}

.tr__id {
  font-size: 11.5px;
  color: var(--text-faint);
}

.tr__error {
  flex: 1;
  min-width: 120px;
  font-family: var(--font-mono);
  font-size: 11.5px;
  color: var(--danger);
  white-space: nowrap;
  overflow: hidden;
  text-overflow: ellipsis;
}

.tr__tail {
  display: flex;
  align-items: center;
  gap: 12px;
  flex: none;
  margin-left: auto;
}

.tr__duration {
  font-family: var(--font-mono);
  font-size: 12.5px;
  color: var(--text-muted);
  font-variant-numeric: tabular-nums;
}

/* 展开面板 */
.tr__panel {
  padding: 4px 20px 16px 44px;
  display: flex;
  flex-direction: column;
  gap: 8px;
}

.tr__panel-label {
  font-size: 11px;
  letter-spacing: 0.12em;
  color: var(--text-faint);
}

.tr__hint {
  display: flex;
  align-items: center;
  gap: 8px;
  font-size: 12.5px;
  color: var(--text-muted);
}

.tr__hint--error {
  color: var(--danger);
}
</style>
