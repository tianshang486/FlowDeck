<script setup lang="ts">
/* ============================================================
   SchedulingFields：调度方式 + 超时/重试 共享编辑块
   - 旧 SQL 弹窗（UiPipelinesView）与全屏编辑器（TaskMetaForm）共用，
     收编两处几乎逐行相同的模板与样式
   - 就地修改父组件传入的 state（项目既有约定）
   - 调度方式：不调度 / cron（多行表达式）/ 固定间隔 / 指定时间
   ============================================================ */
import { computed } from 'vue'
import { useI18n } from 'vue-i18n'
import TagRadioGroup from './TagRadioGroup.vue'
import DatePickerField from './DatePickerField.vue'
import NumInput from './NumInput.vue'

export interface ScheduleState {
  schedType: 'none' | 'cron' | 'interval' | 'date'
  cron: string
  /** 固定间隔各段（null = 未填；组装 schedule 时跳过空与 0） */
  intervalWeeks: number | null
  intervalDays: number | null
  intervalHours: number | null
  intervalMinutes: number | null
  intervalSeconds: number | null
  /** 一次性运行时间（schedType=date） */
  runAt: string | null
  timeout: number | null
  retries: number | null
  retry_delay: number | null
  /** 并发策略：parallel=允许并行；skip=上次未结束跳过本次（默认）；cancel_previous=取消旧运行 */
  concurrency: 'parallel' | 'skip' | 'cancel_previous'
}

const props = defineProps<{ state: ScheduleState }>()

const { t } = useI18n()

// computed 保证切换界面语言后选项文案实时更新（setup 期一次性求值会冻结）
const SCHED_OPTIONS = computed(() => [
  { value: 'none', label: t('uitasks.schedNone'), tone: 'neutral' as const },
  { value: 'cron', label: t('uitasks.schedCron'), tone: 'neutral' as const },
  { value: 'interval', label: t('uitasks.schedInterval'), tone: 'info' as const },
  { value: 'date', label: t('uitasks.schedDate'), tone: 'warning' as const },
])

const CONCURRENCY_OPTIONS = computed(() => [
  { value: 'skip', label: t('uitasks.concurrencySkip'), tone: 'info' as const },
  { value: 'cancel_previous', label: t('uitasks.concurrencyCancel'), tone: 'warning' as const },
  { value: 'parallel', label: t('uitasks.concurrencyParallel'), tone: 'neutral' as const },
])

type NumKey =
  | 'intervalWeeks'
  | 'intervalDays'
  | 'intervalHours'
  | 'intervalMinutes'
  | 'intervalSeconds'

const INTERVAL_UNITS: { key: NumKey; label: string }[] = [
  { key: 'intervalWeeks', label: 'uitasks.unitWeek' },
  { key: 'intervalDays', label: 'uitasks.unitDay' },
  { key: 'intervalHours', label: 'uitasks.unitHour' },
  { key: 'intervalMinutes', label: 'uitasks.unitMinute' },
  { key: 'intervalSeconds', label: 'uitasks.unitSecond' },
]
</script>

<template>
  <div class="sf">
    <!-- 调度：类型选择 + 按类型切换编辑器（cron 多时刻 / 固定间隔 / 一次性），仅手动不配 -->
    <div class="sf__field">
      <span class="sf__label">{{ t('uitasks.schedType') }}</span>
      <TagRadioGroup :model-value="props.state.schedType" :options="SCHED_OPTIONS" @update:model-value="(v) => (props.state.schedType = v as ScheduleState['schedType'])" />
    </div>

    <label v-if="props.state.schedType === 'cron'" class="sf__field">
      <span class="sf__label">{{ t('uitasks.fieldCron') }}</span>
      <textarea
        v-model="props.state.cron"
        class="fd-input fd-input--mono sf__textarea"
        rows="2"
        placeholder="0 7 * * *"
      ></textarea>
      <span class="sf__hint">{{ t('uitasks.cronHint') }}</span>
    </label>

    <div v-if="props.state.schedType === 'interval'" class="sf__field">
      <span class="sf__label">{{ t('uitasks.fieldInterval') }}</span>
      <div class="sf__interval">
        <label v-for="unit in INTERVAL_UNITS" :key="unit.key" class="sf__unit">
          <NumInput v-model="props.state[unit.key]" :min="0" placeholder="0" />
          <span>{{ t(unit.label) }}</span>
        </label>
      </div>
      <span class="sf__hint">{{ t('uitasks.intervalHint') }}</span>
    </div>

    <div v-if="props.state.schedType === 'date'" class="sf__field">
      <span class="sf__label">{{ t('uitasks.fieldRunAt') }}</span>
      <DatePickerField v-model="props.state.runAt" type="datetime" />
      <span class="sf__hint">{{ t('uitasks.runAtHint') }}</span>
    </div>

    <div class="sf__field">
      <span class="sf__label">{{ t('uitasks.fieldConcurrency') }}</span>
      <TagRadioGroup
        :model-value="props.state.concurrency"
        :options="CONCURRENCY_OPTIONS"
        @update:model-value="(v) => (props.state.concurrency = v as ScheduleState['concurrency'])"
      />
      <span class="sf__hint">{{ t('uitasks.concurrencyHint') }}</span>
    </div>

    <div class="sf__grid">
      <label class="sf__field">
        <span class="sf__label">{{ t('uitasks.fieldTimeout') }}</span>
        <NumInput v-model="props.state.timeout" :min="0" :placeholder="t('uitasks.noLimit')" />
      </label>

      <div class="sf__grid sf__grid--flush">
        <label class="sf__field">
          <span class="sf__label">{{ t('uitasks.fieldRetries') }}</span>
          <NumInput v-model="props.state.retries" :min="0" />
        </label>
        <label class="sf__field">
          <span class="sf__label">{{ t('uitasks.fieldRetryDelay') }}</span>
          <NumInput v-model="props.state.retry_delay" :min="0" :step="0.1" />
        </label>
      </div>
    </div>
  </div>
</template>

<style scoped>
.sf {
  display: flex;
  flex-direction: column;
  gap: 14px;
}

.sf__grid {
  display: grid;
  grid-template-columns: 1fr 1fr;
  gap: 12px;
}

.sf__grid--flush {
  gap: 8px;
}

.sf__field {
  display: flex;
  flex-direction: column;
  gap: 5px;
  min-width: 0;
}

.sf__label {
  font-size: 12px;
  letter-spacing: 0.04em;
  color: var(--text-muted);
}

.sf__hint {
  font-size: 11px;
  color: var(--text-faint);
  line-height: 1.5;
}

.sf__textarea {
  font-family: var(--font-mono);
  font-size: 12.5px;
  line-height: 1.6;
  resize: none;
}

.sf__interval {
  display: flex;
  gap: 8px;
  flex-wrap: wrap;
}

.sf__unit {
  display: flex;
  align-items: center;
  gap: 6px;
  flex: 1;
  min-width: 0;
}

.sf__unit > span {
  flex: none;
  font-size: 12px;
  color: var(--text-muted);
}
</style>
