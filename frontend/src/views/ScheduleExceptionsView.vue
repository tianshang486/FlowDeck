<script setup lang="ts">
/* ============================================================
   ScheduleExceptionsView：停机日历（路由 /schedule-exceptions）
   - 节假日 / 临时停机：命中日期区间的任务定时触发自动跳过（记录原因）
   - 生效范围可选：全部任务 / 指定任务（多选）
   - 手动「立即运行」不受影响；支持单日（起止相同）或日期区间
   ============================================================ */
import { computed, onMounted, reactive, ref } from 'vue'
import { useI18n } from 'vue-i18n'
import {
  createScheduleException,
  deleteScheduleException,
  getPipelines,
  getScheduleExceptions,
  updateScheduleException,
} from '../api/client'
import type { PipelineListItem, ScheduleExceptionItem } from '../api/types'
import { useAppStore } from '../stores/app'
import { useToast } from '../components/Toast'
import { formatDateTime } from '../composables/format'
import PageHeader from '../components/PageHeader.vue'
import Card from '../components/Card.vue'
import Empty from '../components/Empty.vue'
import Modal from '../components/Modal.vue'
import Btn from '../components/Btn.vue'
import Spinner from '../components/Spinner.vue'
import DatePickerField from '../components/DatePickerField.vue'

const appStore = useAppStore()
const toast = useToast()
const { t } = useI18n()

/* ---------------- 列表 ---------------- */

const rows = ref<ScheduleExceptionItem[]>([])
const pipelines = ref<PipelineListItem[]>([])
const loading = ref(true)
const loadError = ref<string | null>(null)

async function load(): Promise<void> {
  loading.value = true
  loadError.value = null
  appStore.begin()
  try {
    const [list, pl] = await Promise.all([getScheduleExceptions(), getPipelines()])
    rows.value = list.items
    pipelines.value = pl.pipelines
  } catch (error) {
    loadError.value = (error as Error).message || t('downtime.loadFailed')
  } finally {
    loading.value = false
    appStore.end()
  }
}

onMounted(load)

const pipelineName = (id: string): string =>
  pipelines.value.find((p) => p.id === id)?.name ?? id

function scopeText(row: ScheduleExceptionItem): string {
  if (row.scope === 'all') return t('downtime.scopeAll')
  return t('downtime.scopeSelectedCount', { n: row.pipeline_ids.length })
}

function scopeDetail(row: ScheduleExceptionItem): string {
  if (row.scope === 'all') return t('downtime.scopeAllDesc')
  return row.pipeline_ids.map((id) => `${pipelineName(id)} (${id})`).join('\n')
}

function rangeText(row: ScheduleExceptionItem): string {
  return row.start_date === row.end_date
    ? row.start_date
    : `${row.start_date} ~ ${row.end_date}`
}

/** 状态：生效中 / 未来 / 已结束 */
function rowState(row: ScheduleExceptionItem): 'active' | 'upcoming' | 'past' {
  const today = new Date()
  const todayStr = `${today.getFullYear()}-${String(today.getMonth() + 1).padStart(2, '0')}-${String(today.getDate()).padStart(2, '0')}`
  if (todayStr < row.start_date) return 'upcoming'
  if (todayStr > row.end_date) return 'past'
  return 'active'
}

/* ---------------- 新建 / 编辑 ---------------- */

interface FormState {
  range: string | null
  reason: string
  scope: 'all' | 'selected'
  pipeline_ids: string[]
}

const formOpen = ref(false)
const editing = ref<ScheduleExceptionItem | null>(null)
const submitting = ref(false)

const form = reactive<FormState>({ range: null, reason: '', scope: 'all', pipeline_ids: [] })

function openCreate(): void {
  editing.value = null
  form.range = null
  form.reason = ''
  form.scope = 'all'
  form.pipeline_ids = []
  formOpen.value = true
}

function openEdit(row: ScheduleExceptionItem): void {
  editing.value = row
  form.range =
    row.start_date === row.end_date
      ? row.start_date
      : `${row.start_date} ~ ${row.end_date}`
  form.reason = row.reason
  form.scope = row.scope
  form.pipeline_ids = [...row.pipeline_ids]
  formOpen.value = true
}

function closeForm(): void {
  formOpen.value = false
  editing.value = null
}

function togglePipeline(id: string): void {
  const next = new Set(form.pipeline_ids)
  if (next.has(id)) next.delete(id)
  else next.add(id)
  form.pipeline_ids = [...next]
}

const formValid = computed(
  () => !!form.range && form.reason.trim().length > 0 && (form.scope === 'all' || form.pipeline_ids.length > 0),
)

async function submitForm(): Promise<void> {
  if (!form.range) {
    toast.error(t('downtime.rangeRequired'))
    return
  }
  if (!form.reason.trim()) {
    toast.error(t('downtime.reasonRequired'))
    return
  }
  if (form.scope === 'selected' && !form.pipeline_ids.length) {
    toast.error(t('downtime.pipelinesRequired'))
    return
  }
  const [start, end] = form.range.split('~').map((s) => s.trim())
  submitting.value = true
  try {
    const input = {
      start_date: start,
      end_date: end || start,
      reason: form.reason.trim(),
      scope: form.scope,
      pipeline_ids: form.scope === 'selected' ? form.pipeline_ids : undefined,
    }
    if (editing.value) {
      await updateScheduleException(editing.value.id, input)
      toast.success(t('downtime.updated'))
    } else {
      await createScheduleException(input)
      toast.success(t('downtime.created'))
    }
    closeForm()
    await load()
  } catch (error) {
    toast.error((error as Error).message || t('downtime.saveFailed'))
  } finally {
    submitting.value = false
  }
}

/* ---------------- 删除 ---------------- */

const deleteTarget = ref<ScheduleExceptionItem | null>(null)
const deleting = ref(false)

async function confirmDelete(): Promise<void> {
  const target = deleteTarget.value
  if (!target) return
  deleting.value = true
  try {
    await deleteScheduleException(target.id)
    toast.success(t('downtime.deleted'))
    deleteTarget.value = null
    await load()
  } catch (error) {
    toast.error((error as Error).message || t('downtime.deleteFailed'))
  } finally {
    deleting.value = false
  }
}
</script>

<template>
  <div>
    <PageHeader :title="t('downtime.title')" :subtitle="t('downtime.subtitle')">
      <template #actions>
        <Btn size="sm" variant="primary" @click="openCreate">{{ t('downtime.create') }}</Btn>
      </template>
    </PageHeader>

    <Card :padded="false">
      <div v-if="loading" class="page-loading">
        <Spinner :size="15" /> {{ t('common.loading') }}
      </div>
      <Empty
        v-else-if="loadError"
        :title="t('downtime.loadFailed')"
        :description="loadError"
      >
        <Btn size="sm" @click="load">{{ t('common.retry') }}</Btn>
      </Empty>
      <Empty
        v-else-if="!rows.length"
        :title="t('downtime.emptyTitle')"
        :description="t('downtime.emptyDesc')"
      >
        <Btn size="sm" variant="primary" @click="openCreate">{{ t('downtime.create') }}</Btn>
      </Empty>
      <div v-else class="table-scroll">
        <table class="dt-table">
          <thead>
            <tr>
              <th class="col-range">{{ t('downtime.colRange') }}</th>
              <th>{{ t('downtime.colReason') }}</th>
              <th class="col-scope">{{ t('downtime.colScope') }}</th>
              <th class="col-state">{{ t('downtime.colState') }}</th>
              <th class="col-created">{{ t('downtime.colCreated') }}</th>
              <th class="col-actions">{{ t('notifications.colActions') }}</th>
            </tr>
          </thead>
          <tbody>
            <tr v-for="row in rows" :key="row.id">
              <td><code class="dt-range">{{ rangeText(row) }}</code></td>
              <td class="dt-reason">{{ row.reason || '—' }}</td>
              <td class="col-scope">
                <span class="fd-tag" :class="row.scope === 'all' ? 'fd-tag--danger' : 'fd-tag--info'">
                  {{ scopeText(row) }}
                </span>
                <span v-if="row.scope === 'selected'" class="dt-scope-detail" :title="scopeDetail(row)">
                  {{ row.pipeline_ids.map(pipelineName).slice(0, 3).join('、') }}{{ row.pipeline_ids.length > 3 ? '…' : '' }}
                </span>
              </td>
              <td class="col-state">
                <span
                  class="fd-tag"
                  :class="rowState(row) === 'active' ? 'fd-tag--warning' : 'fd-tag--neutral'"
                >
                  {{ t(`downtime.state.${rowState(row)}`) }}
                </span>
              </td>
              <td class="col-created">{{ formatDateTime(row.created_at) }}</td>
              <td>
                <span class="row-actions">
                  <Btn size="sm" @click="openEdit(row)">{{ t('common.edit') }}</Btn>
                  <Btn size="sm" variant="danger" @click="deleteTarget = row">
                    {{ t('common.delete') }}
                  </Btn>
                </span>
              </td>
            </tr>
          </tbody>
        </table>
      </div>
    </Card>

    <!-- ======== 新建 / 编辑 Modal ======== -->
    <Modal
      :open="formOpen"
      :title="editing ? t('downtime.editTitle') : t('downtime.createTitle')"
      width="640px"
      @close="closeForm"
    >
      <div class="form">
        <div class="form__field">
          <span class="form__label">{{ t('downtime.fieldRange') }} <span class="form__star">*</span></span>
          <DatePickerField
            v-model="form.range"
            type="daterange"
            class="form-input"
            :placeholder="t('downtime.rangePlaceholder')"
          />
          <span class="form__hint">{{ t('downtime.rangeHint') }}</span>
        </div>

        <div class="form__field">
          <span class="form__label">{{ t('downtime.fieldReason') }} <span class="form__star">*</span></span>
          <input
            v-model="form.reason"
            class="fd-input form-input"
            type="text"
            maxlength="100"
            :placeholder="t('downtime.reasonPlaceholder')"
          />
          <span class="form__hint">{{ t('downtime.reasonHint') }}</span>
        </div>

        <div class="form__field">
          <span class="form__label">{{ t('downtime.fieldScope') }}</span>
          <div class="scope-checks">
            <label class="scope-check" :class="{ 'scope-check--checked': form.scope === 'all' }">
              <input v-model="form.scope" type="radio" value="all" name="downtime-scope" />
              <span>{{ t('downtime.scopeAll') }}</span>
            </label>
            <label class="scope-check" :class="{ 'scope-check--checked': form.scope === 'selected' }">
              <input v-model="form.scope" type="radio" value="selected" name="downtime-scope" />
              <span>{{ t('downtime.scopeSelected') }}</span>
            </label>
          </div>
        </div>

        <div v-if="form.scope === 'selected'" class="form__field">
          <span class="form__label">{{ t('downtime.fieldPipelines') }}</span>
          <div class="pipeline-picker">
            <label
              v-for="p in pipelines"
              :key="p.id"
              class="pipeline-option"
              :class="{ 'pipeline-option--checked': form.pipeline_ids.includes(p.id) }"
            >
              <input
                type="checkbox"
                :checked="form.pipeline_ids.includes(p.id)"
                @change="togglePipeline(p.id)"
              />
              <span class="pipeline-option__text">
                <span class="pipeline-option__name">{{ p.name }}</span>
                <code class="pipeline-option__id">{{ p.id }}</code>
              </span>
            </label>
          </div>
          <span v-if="!pipelines.length" class="form__hint">{{ t('downtime.noPipelines') }}</span>
          <span v-else class="form__hint">
            {{ t('downtime.pickedCount', { n: form.pipeline_ids.length }) }}
          </span>
        </div>

        <p class="form-note">{{ t('downtime.formNote') }}</p>
      </div>

      <template #footer>
        <Btn size="sm" @click="closeForm">{{ t('common.cancel') }}</Btn>
        <Btn size="sm" variant="primary" :loading="submitting" :disabled="!formValid" @click="submitForm">
          {{ editing ? t('notifications.saveChanges') : t('downtime.create') }}
        </Btn>
      </template>
    </Modal>

    <!-- ======== 删除确认 Modal ======== -->
    <Modal
      :open="deleteTarget !== null"
      :title="t('downtime.deleteTitle')"
      width="440px"
      @close="deleteTarget = null"
    >
      <p class="delete-text">
        {{ t('downtime.deleteConfirmPrefix') }}<strong>{{ deleteTarget ? rangeText(deleteTarget) : '' }}</strong>{{ t('downtime.deleteConfirmSuffix') }}
      </p>
      <template #footer>
        <Btn size="sm" @click="deleteTarget = null">{{ t('common.cancel') }}</Btn>
        <Btn size="sm" variant="danger" :loading="deleting" @click="confirmDelete">
          {{ t('notifications.confirmDelete') }}
        </Btn>
      </template>
    </Modal>
  </div>
</template>

<style scoped>
.table-scroll {
  overflow-x: auto;
}

.dt-table {
  width: 100%;
  table-layout: fixed;
  min-width: 860px;
}

.col-range {
  width: 220px;
}

.col-scope {
  width: 300px;
}

.col-state {
  width: 96px;
}

.col-created {
  width: 150px;
}

.col-actions {
  width: 140px;
}

.dt-range {
  font-family: var(--font-mono);
  font-size: 12.5px;
  color: var(--info);
}

.dt-reason {
  font-size: 13px;
  color: var(--text);
  white-space: nowrap;
  overflow: hidden;
  text-overflow: ellipsis;
}

.dt-scope-detail {
  display: block;
  margin-top: 2px;
  font-size: 11.5px;
  color: var(--text-faint);
  white-space: nowrap;
  overflow: hidden;
  text-overflow: ellipsis;
}

.row-actions {
  display: inline-flex;
  gap: 6px;
}

/* ---------------- 表单 ---------------- */

.form {
  display: flex;
  flex-direction: column;
  gap: 14px;
}

.form__field {
  display: flex;
  flex-direction: column;
  gap: 5px;
  min-width: 0;
}

.form__label {
  font-size: 12px;
  letter-spacing: 0.04em;
  color: var(--text-muted);
}

.form__star {
  color: var(--danger);
}

.form__hint {
  font-size: 11px;
  color: var(--text-faint);
  line-height: 1.5;
}

.form-input {
  width: 100%;
}

.scope-checks {
  display: flex;
  gap: 8px;
}

.scope-check {
  display: flex;
  align-items: center;
  gap: 8px;
  cursor: pointer;
  padding: 6px 12px;
  border: 1px solid transparent;
  border-radius: var(--radius-sm);
  font-size: 13px;
  color: var(--text);
  transition: var(--transition-fast);
}

.scope-check input {
  accent-color: var(--accent);
}

.scope-check--checked {
  border-color: var(--accent-line);
  background: var(--accent-soft);
  color: var(--accent);
}

/* 任务多选（勾选网格）：每项两行（名称在上、id 在下），id 不与名称抢占水平空间 */
.pipeline-picker {
  display: grid;
  grid-template-columns: repeat(auto-fill, minmax(230px, 1fr));
  gap: 6px;
  max-height: 280px;
  overflow-y: auto;
  padding: 8px;
  border: 1px solid var(--border);
  border-radius: var(--radius-sm);
  background: var(--surface-2);
}

.pipeline-option {
  display: flex;
  align-items: center;
  gap: 8px;
  padding: 6px 9px;
  border-radius: var(--radius-xs);
  cursor: pointer;
  min-width: 0;
}

.pipeline-option:hover {
  background: var(--surface-3);
}

.pipeline-option input {
  accent-color: var(--accent);
  flex: none;
}

.pipeline-option--checked {
  background: var(--accent-soft);
}

.pipeline-option__text {
  display: flex;
  flex-direction: column;
  gap: 1px;
  flex: 1;
  min-width: 0;
}

.pipeline-option__name {
  font-size: 12.5px;
  color: var(--text);
  white-space: nowrap;
  overflow: hidden;
  text-overflow: ellipsis;
}

.pipeline-option__id {
  font-family: var(--font-mono);
  font-size: 10.5px;
  color: var(--text-faint);
  white-space: nowrap;
  overflow: hidden;
  text-overflow: ellipsis;
}

.form-note {
  margin: 0;
  padding: 10px 12px;
  border: 1px dashed var(--border-strong);
  border-radius: var(--radius-sm);
  font-size: 12px;
  line-height: 1.6;
  color: var(--text-muted);
}

/* ---------------- 删除 ---------------- */

.delete-text {
  font-size: 13px;
  line-height: 1.7;
  color: var(--text);
}
</style>
