<script setup lang="ts">
/* 补数/回填弹窗（共享）：任务配置页与流水线详情页共用。
   指定日期区间逐日执行，每日 ${data_date} 自动覆盖为该日期。 */
import { computed, ref, watch } from 'vue'
import { useI18n } from 'vue-i18n'
import { backfillUiPipeline } from '../api/client'
import { useToast } from './Toast'
import Modal from './Modal.vue'
import Btn from './Btn.vue'
import DatePickerField from './DatePickerField.vue'
import type { UiTaskType } from '../api/types'

const props = defineProps<{
  open: boolean
  pipelineId: string
  pipelineName: string
  /** 任务类型：HTTP / Python 补数会重复产生真实副作用，打开时额外警示 */
  taskType?: UiTaskType
}>()

/** HTTP / Python 补数是逐日真实执行（外部请求 / 脚本落库），需额外醒目警示 */
const sideEffect = computed<boolean>(
  () => props.taskType === 'http' || props.taskType === 'python',
)

const emit = defineEmits<{ close: []; success: [created: number] }>()

const { t } = useI18n()
const toast = useToast()

const submitting = ref(false)
const startDate = ref('')
const endDate = ref('')

/* 打开时重置：默认补昨天单日（data_date=T-1 语义，最常见场景） */
watch(
  () => props.open,
  (open) => {
    if (!open) return
    const d = new Date(Date.now() - 86_400_000)
    const pad = (n: number) => String(n).padStart(2, '0')
    const yesterday = `${d.getFullYear()}-${pad(d.getMonth() + 1)}-${pad(d.getDate())}`
    startDate.value = yesterday
    endDate.value = yesterday
  },
)

const days = computed<number | null>(() => {
  if (!startDate.value || !endDate.value) return null
  const start = new Date(startDate.value)
  const end = new Date(endDate.value)
  if (Number.isNaN(start.getTime()) || Number.isNaN(end.getTime())) return null
  const n = Math.round((end.getTime() - start.getTime()) / 86_400_000) + 1
  return n > 0 ? n : null
})

async function submit(): Promise<void> {
  if (!days.value) {
    toast.error(t('uitasks.backfillRangeInvalid'))
    return
  }
  submitting.value = true
  try {
    const result = await backfillUiPipeline(props.pipelineId, startDate.value, endDate.value)
    toast.success(t('uitasks.backfillStarted', { n: result.created, name: props.pipelineName }))
    emit('success', result.created)
    emit('close')
  } catch (error) {
    toast.error((error as Error).message || t('uitasks.backfillFailed'))
  } finally {
    submitting.value = false
  }
}
</script>

<template>
  <Modal :open="open" :title="t('uitasks.backfillTitle', { name: pipelineName })" width="480px" @close="emit('close')">
    <div class="backfill">
      <div class="backfill__grid">
        <label class="backfill__field">
          <span class="backfill__label">{{ t('uitasks.backfillStart') }}</span>
          <DatePickerField v-model="startDate" type="date" class="backfill__input" />
        </label>
        <label class="backfill__field">
          <span class="backfill__label">{{ t('uitasks.backfillEnd') }}</span>
          <DatePickerField v-model="endDate" type="date" class="backfill__input" />
        </label>
      </div>
      <p v-if="days" class="backfill__days">
        {{ t('uitasks.backfillDays', { n: days }) }}
      </p>
      <p class="backfill__warn">{{ t('uitasks.backfillWarn') }}</p>
      <p v-if="sideEffect" class="backfill__warn backfill__warn--severe">
        {{ t('uitasks.backfillWarnSideEffect') }}
      </p>
      <p class="backfill__hint">{{ t('uitasks.backfillHint') }}</p>
    </div>
    <template #footer>
      <Btn size="sm" @click="emit('close')">{{ t('common.cancel') }}</Btn>
      <Btn size="sm" variant="primary" :loading="submitting" :disabled="!days" @click="submit">
        {{ t('uitasks.backfillConfirm') }}
      </Btn>
    </template>
  </Modal>
</template>

<style scoped>
.backfill__grid {
  display: grid;
  grid-template-columns: 1fr 1fr;
  gap: 14px;
}

.backfill__field {
  display: flex;
  flex-direction: column;
  gap: 6px;
  min-width: 0;
}

.backfill__label {
  font-size: 12px;
  color: var(--text-muted);
  letter-spacing: 0.04em;
}

.backfill {
  display: flex;
  flex-direction: column;
  gap: 10px;
}

.backfill__days {
  font-size: 12.5px;
  font-family: var(--font-mono);
  color: var(--accent);
}

.backfill__warn {
  padding: 8px 12px;
  border: 1px solid rgba(240, 85, 77, 0.4);
  border-radius: var(--radius-sm);
  background: var(--danger-soft);
  color: var(--danger);
  font-size: 12px;
  line-height: 1.55;
}

/* HTTP / Python 补数的额外警示：更粗的边框强调「会产生真实副作用」 */
.backfill__warn--severe {
  border-width: 2px;
  font-weight: 500;
}

.backfill__hint {
  font-size: 11.5px;
  color: var(--text-faint);
  line-height: 1.6;
}
</style>
