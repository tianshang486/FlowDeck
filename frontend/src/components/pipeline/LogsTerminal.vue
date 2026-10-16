<script setup lang="ts">
/* ============================================================
   LogsTerminal：日志终端（JetBrains Mono · 深色面板）
   - 首次 GET /runs/{id}/logs 全量渲染（JSONL 逐行解析、level 着色）
   - active（run 为 running/pending）时连 WS /api/ws/logs/{id} 实时追加
   - 自动滚动开关（默认开，上滚暂停、回底部恢复）；行数上限 5000
   - refresh()：终态时父组件调用，全量重拉一次补齐
   ============================================================ */
import { computed, nextTick, onBeforeUnmount, onMounted, ref, watch } from 'vue'
import { useI18n } from 'vue-i18n'
import { getRunLogs, openLogStream } from '../../api/client'
import type { LogLine } from '../../api/types'
import Spinner from '../Spinner.vue'

/** 终端展示条目（exc_info 展开为独立红行） */
interface Entry {
  key: string
  time: string
  level: string
  task: string | null
  message: string
  tone: 'error' | 'warning' | 'info'
}

const props = withDefaults(
  defineProps<{
    runId: number | string
    active: boolean
  }>(),
  {
    active: false,
  },
)

const MAX_LINES = 5000

const { t } = useI18n()

const entries = ref<Entry[]>([])
const loading = ref(true)
const loadError = ref<string | null>(null)
const wsConnected = ref(false)
const capped = ref(false)

/* 手动开关 + 滚动位置共同决定是否跟随 */
const followToggle = ref(true)
const nearBottom = ref(true)

const follow = computed(() => followToggle.value && nearBottom.value)

const scrollRef = ref<HTMLElement | null>(null)

/* ---------------- 行解析 ---------------- */

/** "2026-10-15T12:34:56.789+08:00" → "12:34:56.789" */
function timeOf(iso: string): string {
  if (!iso) return '--:--:--'
  const tIndex = iso.indexOf('T')
  const time = tIndex >= 0 ? iso.slice(tIndex + 1) : iso
  return time.replace(/[+-]\d{2}:\d{2}$/u, '').replace(/Z$/u, '')
}

function toneOf(level: string): Entry['tone'] {
  const upper = level.toUpperCase()
  if (upper === 'ERROR' || upper === 'CRITICAL') return 'error'
  if (upper === 'WARNING' || upper === 'WARN') return 'warning'
  return 'info'
}

let lineSeq = 0

function toEntries(line: LogLine): Entry[] {
  const list: Entry[] = [
    {
      key: `l${lineSeq++}`,
      time: timeOf(line.timestamp ?? ''),
      level: (line.level ?? 'INFO').toUpperCase(),
      task: line.task ?? null,
      message: line.message ?? '',
      tone: toneOf(line.level ?? ''),
    },
  ]
  const exc = (line as { exc_info?: unknown }).exc_info
  if (typeof exc === 'string' && exc.trim()) {
    for (const chunk of exc.trim().split('\n')) {
      if (!chunk.trim()) continue
      list.push({
        key: `l${lineSeq++}`,
        time: timeOf(line.timestamp ?? ''),
        level: 'ERROR',
        task: line.task ?? null,
        message: chunk,
        tone: 'error',
      })
    }
  }
  return list
}

function pushEntries(list: Entry[]): void {
  if (!list.length) return
  entries.value.push(...list)
  if (entries.value.length > MAX_LINES) {
    entries.value.splice(0, entries.value.length - MAX_LINES)
    capped.value = true
  }
}

/* ---------------- 滚动跟随 ---------------- */

function isNearBottom(): boolean {
  const el = scrollRef.value
  if (!el) return true
  return el.scrollHeight - el.scrollTop - el.clientHeight < 48
}

function scrollToBottom(): void {
  const el = scrollRef.value
  if (el) el.scrollTop = el.scrollHeight
}

function onScroll(): void {
  nearBottom.value = isNearBottom()
}

watch(
  () => entries.value.length,
  () => {
    if (follow.value) {
      void nextTick(scrollToBottom)
    }
  },
)

function toggleFollow(): void {
  followToggle.value = !followToggle.value
  if (followToggle.value) {
    nearBottom.value = true
    void nextTick(scrollToBottom)
  }
}

/* ---------------- 全量加载 ---------------- */

async function load(): Promise<void> {
  loading.value = entries.value.length === 0
  loadError.value = null
  try {
    const lines = await getRunLogs(props.runId)
    const list: Entry[] = []
    for (const line of lines) list.push(...toEntries(line))
    if (list.length > MAX_LINES) {
      list.splice(0, list.length - MAX_LINES)
      capped.value = true
    }
    entries.value = list
    if (follow.value) void nextTick(scrollToBottom)
  } catch (error) {
    loadError.value = (error as Error).message || t('run.logsLoadFailed')
  } finally {
    loading.value = false
  }
}

/** 终态时父组件调用：全量重拉一次，补齐断线窗口内可能缺失的日志 */
function refresh(): void {
  if (loading.value) return
  void load()
}

defineExpose({ refresh })

/* ---------------- WS 实时流 ---------------- */

let closeStream: (() => void) | null = null

function connectStream(): void {
  if (closeStream || !props.active) return
  closeStream = openLogStream(props.runId, {
    onLine: (line: LogLine) => {
      pushEntries(toEntries(line))
    },
    onOpen: () => {
      wsConnected.value = true
    },
    onClose: () => {
      wsConnected.value = false
    },
    onError: () => {
      wsConnected.value = false
    },
  })
}

function disconnectStream(): void {
  if (closeStream) {
    closeStream()
    closeStream = null
  }
  wsConnected.value = false
}

watch(
  () => props.active,
  (active) => {
    if (!active) disconnectStream()
  },
)

/* ---------------- 生命周期 ---------------- */

onMounted(async () => {
  await load()
  if (props.active) connectStream()
})

onBeforeUnmount(disconnectStream)

const errorCount = computed(() => entries.value.filter((entry) => entry.tone === 'error').length)
const warnCount = computed(() => entries.value.filter((entry) => entry.tone === 'warning').length)
</script>

<template>
  <section class="term">
    <!-- 终端顶栏 -->
    <header class="term__bar">
      <div class="term__title-wrap">
        <span class="term__title-icon" aria-hidden="true">
          <svg viewBox="0 0 16 16" fill="none">
            <path d="M2.5 4.5 L6 8 L2.5 11.5 M8 12 H13.5" stroke="currentColor" stroke-width="1.5" stroke-linecap="round" stroke-linejoin="round" />
          </svg>
        </span>
        <span class="term__title">{{ t('run.logsTitle') }}</span>
        <span
          v-if="props.active"
          class="term__ws"
          :class="wsConnected ? 'term__ws--on' : 'term__ws--off'"
        >
          <span class="term__ws-dot" />
          {{ wsConnected ? t('run.wsConnected') : t('run.wsConnecting') }}
        </span>
        <span v-else class="term__ws term__ws--done">{{ t('run.wsEnded') }}</span>
      </div>

      <div class="term__stats">
        <span v-if="errorCount" class="term__stat term__stat--error">ERROR {{ errorCount }}</span>
        <span v-if="warnCount" class="term__stat term__stat--warn">WARN {{ warnCount }}</span>
        <span class="term__stat">
          {{ t('run.lineCount', { n: entries.length }) }}<template v-if="capped">{{ t('run.lineCapped', { max: MAX_LINES }) }}</template>
        </span>
        <button
          type="button"
          class="term__follow"
          :class="{ 'term__follow--on': followToggle }"
          :title="followToggle ? t('run.followOnTitle') : t('run.followOffTitle')"
          @click="toggleFollow"
        >
          <svg viewBox="0 0 14 14" fill="none" aria-hidden="true">
            <path d="M7 2 V11 M4 8.5 L7 11.5 L10 8.5" stroke="currentColor" stroke-width="1.5" stroke-linecap="round" stroke-linejoin="round" />
          </svg>
          {{ followToggle ? t('run.followOn') : t('run.followOff') }}
        </button>
      </div>
    </header>

    <!-- 日志滚动区 -->
    <div ref="scrollRef" class="term__scroll" @scroll="onScroll">
      <div v-if="loading" class="term__hint"><Spinner :size="13" /> {{ t('run.logsLoading') }}</div>
      <p v-else-if="loadError" class="term__hint term__hint--error">{{ loadError }}</p>
      <div v-else-if="!entries.length" class="term__hint">
        {{ t('run.logsEmpty') }}<template v-if="props.active">{{ t('run.logsWaiting') }}</template>
      </div>
      <div v-else class="term__lines">
        <div
          v-for="entry in entries"
          :key="entry.key"
          class="term__line"
          :class="`term__line--${entry.tone}`"
        >
          <span class="term__time">{{ entry.time }}</span>
          <span class="term__level">{{ entry.level }}</span>
          <span v-if="entry.task" class="term__task">{{ entry.task }}</span>
          <span class="term__msg">{{ entry.message }}</span>
        </div>
        <div v-if="props.active && !capped" class="term__cursor" aria-hidden="true" />
      </div>
    </div>
  </section>
</template>

<style scoped>
.term {
  display: flex;
  flex-direction: column;
  min-height: 320px;
  flex: 1;
  background: var(--bg-soft);
  border: 1px solid var(--card-border);
  border-radius: var(--radius-lg);
  overflow: hidden;
  box-shadow: var(--shadow-1), var(--card-inset);
}

/* ---- 顶栏 ---- */
.term__bar {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 12px;
  flex-wrap: wrap;
  padding: 9px 16px;
  background: var(--surface);
  border-bottom: 1px solid var(--border);
}

.term__title-wrap {
  display: flex;
  align-items: center;
  gap: 10px;
  min-width: 0;
}

.term__title-icon {
  display: flex;
  align-items: center;
  justify-content: center;
  width: 22px;
  height: 22px;
  border-radius: var(--radius-xs);
  background: var(--accent-soft);
  border: 1px solid var(--accent-line);
  color: var(--accent);
}

.term__title-icon svg {
  width: 13px;
  height: 13px;
}

.term__title {
  font-family: var(--font-display);
  font-size: 13px;
  font-weight: 600;
  letter-spacing: 0.05em;
  color: var(--text-strong);
}

.term__ws {
  display: inline-flex;
  align-items: center;
  gap: 6px;
  font-size: 11.5px;
  color: var(--text-muted);
}

.term__ws-dot {
  width: 7px;
  height: 7px;
  border-radius: 50%;
}

.term__ws--on .term__ws-dot {
  background: var(--success);
  animation: fd-pulse 1.8s ease-out infinite;
}

.term__ws--on {
  color: var(--success);
}

.term__ws--off .term__ws-dot {
  background: var(--pending);
}

.term__ws--done {
  color: var(--text-faint);
}

.term__stats {
  display: flex;
  align-items: center;
  gap: 12px;
  flex-wrap: wrap;
}

.term__stat {
  font-family: var(--font-mono);
  font-size: 11px;
  color: var(--text-faint);
  font-variant-numeric: tabular-nums;
}

.term__stat--error {
  color: var(--danger);
}

.term__stat--warn {
  color: var(--warning);
}

.term__follow {
  display: inline-flex;
  align-items: center;
  gap: 5px;
  padding: 3px 10px;
  border: 1px solid var(--border-strong);
  border-radius: var(--radius-pill);
  background: none;
  font-size: 11.5px;
  color: var(--text-muted);
  cursor: pointer;
  transition: var(--transition-fast);
}

.term__follow svg {
  width: 11px;
  height: 11px;
}

.term__follow--on {
  color: var(--accent);
  border-color: var(--accent-line);
  background: var(--accent-soft);
}

.term__follow:hover {
  color: var(--accent-strong);
  border-color: var(--accent-line);
}

/* ---- 滚动区 ---- */
.term__scroll {
  flex: 1;
  overflow-y: auto;
  padding: 10px 0 14px;
  font-family: var(--font-mono);
  font-size: 12.5px;
  line-height: 1.75;
  overscroll-behavior: contain;
}

.term__hint {
  display: flex;
  align-items: center;
  gap: 8px;
  padding: 22px 0;
  justify-content: center;
  color: var(--text-muted);
  font-size: 12.5px;
}

.term__hint--error {
  color: var(--danger);
}

.term__lines {
  display: flex;
  flex-direction: column;
}

.term__line {
  display: flex;
  align-items: baseline;
  gap: 10px;
  padding: 0 16px;
  white-space: pre-wrap;
  word-break: break-all;
}

.term__line:hover {
  background: rgba(139, 150, 168, 0.07);
}

.term__time {
  flex: none;
  color: var(--text-faint);
  font-variant-numeric: tabular-nums;
}

.term__level {
  flex: none;
  width: 52px;
  font-size: 11px;
  font-weight: 700;
  letter-spacing: 0.04em;
  color: var(--pending);
}

.term__line--error .term__level,
.term__line--error .term__msg {
  color: var(--danger);
}

.term__line--warning .term__level,
.term__line--warning .term__msg {
  color: var(--warning);
}

.term__task {
  flex: none;
  font-size: 11px;
  color: var(--info);
  background: var(--info-soft);
  border: 1px solid rgba(56, 209, 230, 0.25);
  border-radius: var(--radius-xs);
  padding: 0 6px;
  max-width: 160px;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.term__msg {
  color: var(--text);
  min-width: 0;
}

/* 活动光标：运行中的终端闪烁光标，仪表感 */
.term__cursor {
  margin: 2px 16px 0;
  width: 8px;
  height: 14px;
  background: var(--accent);
  animation: term-blink 1.05s steps(1) infinite;
  box-shadow: 0 0 8px rgba(245, 165, 36, 0.6);
}

@keyframes term-blink {
  50% {
    opacity: 0;
  }
}
</style>
