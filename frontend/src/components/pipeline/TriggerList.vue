<script setup lang="ts">
/* ============================================================
   TriggerList：触发器行 + 可展开「未来执行计划」+ 禁用/启用
   ============================================================ */
import { computed, reactive, ref, watch } from 'vue'
import { useI18n } from 'vue-i18n'
import { getNextRuns, disableTrigger, enableTrigger } from '../../api/client'
import type { TriggerInfo, TriggerNextRuns } from '../../api/types'
import { formatDateTime, formatRelative } from '../../composables/format'
import { useToast } from '../Toast'
import Modal from '../Modal.vue'
import Btn from '../Btn.vue'
import Empty from '../Empty.vue'
import Spinner from '../Spinner.vue'

const props = withDefaults(
  defineProps<{
    pipelineId: string
    triggers: TriggerInfo[]
  }>(),
  {
    triggers: () => [],
  },
)

const emit = defineEmits<{
  refresh: []
}>()

const toast = useToast()

const { t } = useI18n()

/* ---------------- 未来执行计划（首次展开时统一拉取） ---------------- */

const expanded = reactive<Record<string, boolean>>({})
const nextRunsMap = ref<Record<string, string[]> | null>(null)
const planLoading = ref(false)
const planError = ref<string | null>(null)

async function fetchPlans(): Promise<void> {
  if (planLoading.value || nextRunsMap.value) return
  planLoading.value = true
  planError.value = null
  try {
    const data: { triggers: TriggerNextRuns[] } = await getNextRuns(props.pipelineId, 5)
    const map: Record<string, string[]> = {}
    for (const item of data.triggers) map[item.trigger_id] = item.next_runs
    nextRunsMap.value = map
  } catch (error) {
    planError.value = (error as Error).message || t('detail.planLoadFailed')
  } finally {
    planLoading.value = false
  }
}

function togglePlan(trigger: TriggerInfo): void {
  expanded[trigger.id] = !expanded[trigger.id]
  if (expanded[trigger.id]) void fetchPlans()
}

function planOf(trigger: TriggerInfo): string[] {
  return nextRunsMap.value?.[trigger.id] ?? []
}

/* pipeline 变更时重置缓存 */
watch(
  () => props.pipelineId,
  () => {
    nextRunsMap.value = null
    planError.value = null
    for (const key of Object.keys(expanded)) delete expanded[key]
  },
)

/* ---------------- 禁用 / 启用（确认 → 调接口 → 刷新） ---------------- */

const pendingTrigger = ref<TriggerInfo | null>(null)
const toggling = ref(false)

function askToggle(trigger: TriggerInfo): void {
  pendingTrigger.value = trigger
}

async function confirmToggle(): Promise<void> {
  const trigger = pendingTrigger.value
  if (!trigger) return
  toggling.value = true
  try {
    if (trigger.disabled) {
      await enableTrigger(props.pipelineId, trigger.id)
      toast.success(t('detail.triggerEnabledToast', { name: trigger.name }))
    } else {
      await disableTrigger(props.pipelineId, trigger.id)
      toast.success(t('detail.triggerDisabledToast', { name: trigger.name }))
    }
    pendingTrigger.value = null
    emit('refresh')
  } catch (error) {
    toast.error((error as Error).message || t('common.operationFailed'))
  } finally {
    toggling.value = false
  }
}

const hasTriggers = computed(() => props.triggers.length > 0)
</script>

<template>
  <div>
    <ul v-if="hasTriggers" class="triggers">
      <li v-for="trigger in triggers" :key="trigger.id" class="trigger" :class="{ 'trigger--disabled': trigger.disabled }">
        <div class="trigger__main">
          <div class="trigger__head">
            <span class="trigger__name">{{ trigger.name }}</span>
            <code class="trigger__id">{{ trigger.id }}</code>
            <span v-if="trigger.disabled" class="fd-tag fd-tag--danger">{{ t('detail.chipDisabled') }}</span>
            <span v-else-if="trigger.paused" class="fd-tag fd-tag--warning">{{ t('detail.chipCodePaused') }}</span>
          </div>
          <div class="trigger__meta">
            <code class="trigger__schedule" :title="trigger.schedule_desc">
              {{ trigger.schedule_desc }}
            </code>
            <span class="trigger__next">
              {{ t('detail.nextRunLabel') }}
              <span v-if="trigger.next_run_time" class="trigger__next-time" :title="formatDateTime(trigger.next_run_time)">
                {{ formatRelative(trigger.next_run_time) }}
              </span>
              <span v-else class="trigger__next-none">—</span>
            </span>
          </div>
        </div>

        <div class="trigger__actions">
          <button
            class="plan-toggle"
            :class="{ 'plan-toggle--open': expanded[trigger.id] }"
            @click="togglePlan(trigger)"
          >
            <svg viewBox="0 0 12 12" fill="none" aria-hidden="true">
              <path d="M3 5 L6 8 L9 5" stroke="currentColor" stroke-width="1.5" stroke-linecap="round" stroke-linejoin="round" />
            </svg>
            {{ t('detail.planToggle') }}
          </button>
          <button
            class="trigger__toggle"
            :class="trigger.disabled ? 'trigger__toggle--enable' : 'trigger__toggle--disable'"
            @click="askToggle(trigger)"
          >
            {{ trigger.disabled ? t('common.enable') : t('common.disable') }}
          </button>
        </div>

        <!-- 未来执行计划（等宽时间列表） -->
        <div v-if="expanded[trigger.id]" class="trigger__plan">
          <div v-if="planLoading" class="trigger__plan-hint"><Spinner :size="12" /> {{ t('detail.planLoading') }}</div>
          <p v-else-if="planError" class="trigger__plan-hint trigger__plan-hint--error">{{ planError }}</p>
          <ol v-else-if="planOf(trigger).length" class="plan-list">
            <li v-for="(time, i) in planOf(trigger)" :key="i" class="plan-list__item">
              <span class="plan-list__index">{{ i + 1 }}</span>
              <span class="plan-list__time">{{ formatDateTime(time) }}</span>
              <span class="plan-list__rel">{{ formatRelative(time) }}</span>
            </li>
          </ol>
          <p v-else class="trigger__plan-hint">{{ t('detail.triggerNoPlan') }}</p>
        </div>
      </li>
    </ul>

    <Empty
      v-else
      :title="t('detail.manualOnlyTitle')"
      :description="t('detail.manualOnlyDesc')"
    />

    <!-- 禁用/启用确认 -->
    <Modal :open="pendingTrigger !== null" :title="pendingTrigger && pendingTrigger.disabled ? t('detail.enableTriggerTitle') : t('detail.disableTriggerTitle')" width="440px" @close="pendingTrigger = null">
      <p v-if="pendingTrigger" class="confirm-text">
        <template v-if="!pendingTrigger.disabled">
          {{ t('detail.disableConfirmA') }}<strong>{{ pendingTrigger.name }}</strong>{{ t('detail.disableConfirmB') }}<code>{{ pendingTrigger.id }}</code>{{ t('detail.disableConfirmC') }}<br />
          {{ t('detail.disableConfirmD') }}
        </template>
        <template v-else>
          {{ t('detail.enableConfirmA') }}<strong>{{ pendingTrigger.name }}</strong>{{ t('detail.enableConfirmB') }}<code>{{ pendingTrigger.id }}</code>{{ t('detail.enableConfirmC') }}<br />
          {{ t('detail.enableConfirmD') }}
        </template>
      </p>
      <template #footer>
        <Btn size="sm" @click="pendingTrigger = null">{{ t('common.cancel') }}</Btn>
        <Btn
          size="sm"
          variant="primary"
          :loading="toggling"
          @click="confirmToggle"
        >
          {{ pendingTrigger && pendingTrigger.disabled ? t('detail.confirmEnable') : t('detail.confirmDisable') }}
        </Btn>
      </template>
    </Modal>
  </div>
</template>

<style scoped>
.triggers {
  display: flex;
  flex-direction: column;
}

.trigger {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 8px 12px;
  padding: 12px 20px;
  border-bottom: 1px solid var(--border);
}

.trigger:last-child {
  border-bottom: none;
}

.trigger--disabled .trigger__name {
  text-decoration: line-through;
  color: var(--text-faint);
}

.trigger__main {
  flex: 1;
  min-width: 240px;
  display: flex;
  flex-direction: column;
  gap: 5px;
}

.trigger__head {
  display: flex;
  align-items: center;
  gap: 10px;
  flex-wrap: wrap;
}

.trigger__name {
  font-family: var(--font-display);
  font-size: 13.5px;
  font-weight: 600;
  color: var(--text-strong);
}

.trigger__id {
  font-size: 11.5px;
  color: var(--text-faint);
}

/* 状态标签用 .fd-tag + fd-tag--* 变体（styles/shared.css） */

.trigger__meta {
  display: flex;
  align-items: center;
  gap: 14px;
  flex-wrap: wrap;
}

.trigger__schedule {
  font-size: 12px;
  color: var(--info);
  background: var(--surface-2);
  border: 1px solid var(--border);
  border-radius: var(--radius-xs);
  padding: 1px 7px;
  max-width: 260px;
  white-space: nowrap;
  overflow: hidden;
  text-overflow: ellipsis;
}

.trigger__next {
  font-size: 12px;
  color: var(--text-muted);
}

.trigger__next-time {
  font-family: var(--font-mono);
  color: var(--text);
}

.trigger__next-none {
  color: var(--text-faint);
}

/* ---- 行操作 ---- */
.trigger__actions {
  display: flex;
  align-items: center;
  gap: 8px;
  flex: none;
}

.plan-toggle {
  display: inline-flex;
  align-items: center;
  gap: 4px;
  padding: 4px 10px;
  border: 1px solid transparent;
  border-radius: var(--radius-sm);
  background: none;
  color: var(--text-muted);
  font-size: 12px;
  cursor: pointer;
  transition: var(--transition-fast);
}

.plan-toggle svg {
  width: 11px;
  height: 11px;
  transition: transform var(--transition-base);
}

.plan-toggle:hover {
  color: var(--accent);
  border-color: var(--accent-line);
  background: var(--accent-soft);
}

.plan-toggle--open svg {
  transform: rotate(180deg);
}

.trigger__toggle {
  padding: 4px 11px;
  border-radius: var(--radius-sm);
  border: 1px solid var(--border-strong);
  background: transparent;
  font-size: 12px;
  cursor: pointer;
  transition: var(--transition-fast);
}

.trigger__toggle--disable:hover {
  color: var(--danger);
  border-color: rgba(240, 85, 77, 0.45);
  background: var(--danger-soft);
}

.trigger__toggle--enable:hover {
  color: var(--success);
  border-color: rgba(52, 211, 153, 0.4);
  background: var(--success-soft);
}

/* ---- 未来执行计划 ---- */
.trigger__plan {
  flex-basis: 100%;
  border-top: 1px dashed var(--border);
  padding-top: 10px;
  margin-top: 2px;
}

.plan-list {
  display: flex;
  flex-direction: column;
  gap: 4px;
}

.plan-list__item {
  display: flex;
  align-items: center;
  gap: 12px;
}

.plan-list__index {
  flex: none;
  width: 18px;
  font-family: var(--font-mono);
  font-size: 11px;
  color: var(--accent);
  text-align: right;
}

.plan-list__time {
  font-family: var(--font-mono);
  font-size: 12.5px;
  color: var(--text);
  font-variant-numeric: tabular-nums;
}

.plan-list__rel {
  margin-left: auto;
  font-size: 12px;
  color: var(--text-faint);
}

.trigger__plan-hint {
  display: flex;
  align-items: center;
  gap: 8px;
  font-size: 12.5px;
  color: var(--text-muted);
}

.trigger__plan-hint--error {
  color: var(--danger);
}

.confirm-text {
  font-size: 13.5px;
  line-height: 1.7;
}

.confirm-text code {
  font-size: 12px;
}
</style>
