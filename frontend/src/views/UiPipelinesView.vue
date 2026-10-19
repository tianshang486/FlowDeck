<script setup lang="ts">
/* ============================================================
   UiPipelinesView：界面定义的 SQL/存储过程任务（路由 /ui-tasks）
   - 任务表格：类型徽标 / 数据源 / cron / 超时与重试 / 启用开关 / 注册状态
   - 新建/编辑 Modal：SQL 脚本或存储过程直接在界面写，保存即生效（免重启）
   - 时间变量预览：${data_date}（T-1）等占位符渲染结果弹窗
   - 补数/回填 Modal：指定历史日期区间逐日执行（每日覆盖 data_date）
   - 删除确认 Modal；运行/暂停/历史复用流水线详情页
   ============================================================ */
import { computed, onMounted, reactive, ref } from 'vue'
import { useRouter } from 'vue-router'
import { useI18n } from 'vue-i18n'
import {
  createUiPipeline,
  deleteUiPipeline,
  getUiDatasources,
  getUiPipelines,
  previewUiSql,
  testUiDatasource,
  updateUiPipeline,
} from '../api/client'
import type { UiDatasource, UiDatasourceTestResult } from '../api/client'
import type { UiPipeline, UiTaskType } from '../api/types'
import { useAppStore } from '../stores/app'
import { useToast } from '../components/Toast'
import { formatDateTime } from '../composables/format'
import PageHeader from '../components/PageHeader.vue'
import Card from '../components/Card.vue'
import Empty from '../components/Empty.vue'
import Modal from '../components/Modal.vue'
import Btn from '../components/Btn.vue'
import Spinner from '../components/Spinner.vue'
import ToggleSwitch from '../components/notifications/ToggleSwitch.vue'
import BackfillModal from '../components/BackfillModal.vue'
import DatePickerField from '../components/DatePickerField.vue'

const router = useRouter()
const appStore = useAppStore()
const toast = useToast()
const { t } = useI18n()

/* ---------------- 列表 ---------------- */

const rows = ref<UiPipeline[]>([])
const datasources = ref<UiDatasource[]>([])
/** 当前表单选中的数据源（用于驱动缺失提示） */
const selectedDatasource = computed(
  () => datasources.value.find((d) => d.name === form.datasource) ?? null,
)

/** 驱动缺失提示文案（toast 与常驻 hint 共用，单一事实源）。
 * 自定义 ODBC 串的特殊库（DRIVER= 非 SQL Server，如 ClickHouse）不误导到
 * 微软驱动页，指向该数据库官方渠道；未写 DRIVER= 时提示无法自动判断。 */
function driverWarnMessage(ds: UiDatasource | null): string | null {
  if (!ds) return null
  if (ds.driver_installed === false) {
    if (ds.kind === 'sqlalchemy') {
      // 通用方言路径：方言包未装 → 引导 pip 安装对应方言包
      return t('uitasks.driverMissingDialect', { scheme: ds.driver })
    }
    if (ds.kind === 'mssql') {
      if (ds.driver?.toLowerCase().includes('sql server')) {
        return t('uitasks.driverMissingOdbc', { driver: ds.driver })
      }
      if (!ds.driver) {
        return t('uitasks.driverMissingPyodbc', { hint: ds.install_hint })
      }
      return ds.install_hint
        ? t('uitasks.driverMissingOdbcCustom', {
            driver: ds.driver,
            hint: ds.install_hint,
          })
        : t('uitasks.driverMissingOdbcCustomSys', { driver: ds.driver })
    }
    return t('uitasks.driverMissingPip', {
      kind: ds.kind,
      hint: ds.install_hint,
    })
  }
  // driver_installed=null：自定义 ODBC 串未写 DRIVER=，无法判断 → 不弹
  // toast（仅常驻 hint 提醒），避免「无法判断」也骚扰弹窗
  if (ds.driver_installed === null && ds.kind === 'mssql') {
    return t('uitasks.driverUnknownHint')
  }
  return null
}

const driverWarn = computed(() => driverWarnMessage(selectedDatasource.value))

/** 选择数据源时驱动未安装 → toast 弹窗提醒（表单下方另有常驻 hint） */
function onDatasourceChange() {
  resetDsTest()
  const ds = selectedDatasource.value
  if (ds?.driver_installed !== false) return
  const msg = driverWarnMessage(ds)
  if (msg) toast.warning(msg, 6000)
}

/* ---------------- 数据源连通性测试 ---------------- */

const testingDs = ref(false)
const dsTestResult = ref<UiDatasourceTestResult | null>(null)
/** 测试失败的完整错误详情（方言未装/驱动缺失等已转译的中文提示） */
const dsTestError = ref<string | null>(null)

function resetDsTest(): void {
  dsTestResult.value = null
  dsTestError.value = null
}

/** 测试当前选中数据源：与任务执行同一路径（连接 + SELECT 1），
 * 结果就地展示（成功耗时徽标 / 失败红色徽标 + 详情），不弹 toast */
async function testDatasource(): Promise<void> {
  if (!form.datasource || testingDs.value) return
  testingDs.value = true
  resetDsTest()
  try {
    const result = await testUiDatasource(form.datasource)
    dsTestResult.value = result
    if (!result.ok) dsTestError.value = result.error ?? t('uitasks.testFailGeneric')
  } catch (error) {
    // 404（数据源刚被删除）等请求级错误
    dsTestError.value = (error as Error).message || t('uitasks.testFailGeneric')
  } finally {
    testingDs.value = false
  }
}

const loading = ref(true)
const loadError = ref<string | null>(null)

async function load(): Promise<void> {
  loading.value = true
  loadError.value = null
  appStore.begin()
  try {
    const [list, ds] = await Promise.all([getUiPipelines(), getUiDatasources()])
    rows.value = list.items
    datasources.value = ds.datasources
  } catch (error) {
    loadError.value = (error as Error).message || t('uitasks.loadFailed')
  } finally {
    loading.value = false
    appStore.end()
  }
}

onMounted(load)

function openDetail(row: UiPipeline): void {
  if (row.registered) void router.push(`/pipelines/${encodeURIComponent(row.id)}`)
}

/* ---------------- 启用开关 ---------------- */

const togglingId = ref<string | null>(null)

async function onToggle(row: UiPipeline, enabled: boolean): Promise<void> {
  togglingId.value = row.id
  try {
    await updateUiPipeline(row.id, toInput(row, enabled))
    toast.success(t(enabled ? 'uitasks.taskEnabled' : 'uitasks.taskDisabled', { name: row.name }))
    await load()
  } catch (error) {
    toast.error((error as Error).message || t('uitasks.saveFailed'))
  } finally {
    togglingId.value = null
  }
}

function toInput(row: UiPipeline, enabled: boolean) {
  return {
    name: row.name,
    description: row.description,
    task_type: row.task_type,
    sql_text: row.sql_text,
    params: row.params,
    datasource: row.datasource,
    cron: row.cron,
    schedule: row.schedule,
    timeout_seconds: row.timeout_seconds,
    retries: row.retries,
    retry_delay: row.retry_delay,
    enabled,
  }
}

/* ---------------- 新建 / 编辑 ---------------- */

interface ParamRow {
  key: string
  value: string
}

/** 调度类型：仅手动 / cron 多时刻 / 固定间隔 / 一次性 */
type SchedType = 'none' | 'cron' | 'interval' | 'date'

interface TaskFormState {
  id: string
  name: string
  description: string
  task_type: UiTaskType
  datasource: string
  sql_text: string
  paramRows: ParamRow[]
  schedType: SchedType
  cron: string
  intervalWeeks: string
  intervalDays: string
  intervalHours: string
  intervalMinutes: string
  intervalSeconds: string
  runAt: string | null
  timeout: number | null
  retries: number | null
  retry_delay: number | null
  enabled: boolean
}

const formOpen = ref(false)
const editing = ref<UiPipeline | null>(null)
const submitting = ref(false)

const emptyForm = (): TaskFormState => ({
  id: '',
  name: '',
  description: '',
  task_type: 'sql',
  datasource: '',
  sql_text: '',
  paramRows: [],
  schedType: 'cron',
  cron: '',
  intervalWeeks: '',
  intervalDays: '',
  intervalHours: '',
  intervalMinutes: '',
  intervalSeconds: '',
  runAt: null,
  timeout: null,
  retries: 0,
  retry_delay: 0,
  enabled: true,
})

const form = reactive<TaskFormState>(emptyForm())

function openCreate(): void {
  editing.value = null
  Object.assign(form, emptyForm())
  if (datasources.value.length && !form.datasource) form.datasource = datasources.value[0].name
  formOpen.value = true
}

function openEdit(row: UiPipeline): void {
  editing.value = row
  Object.assign(form, emptyForm())
  form.id = row.id
  form.name = row.name
  form.description = row.description ?? ''
  form.task_type = row.task_type
  form.datasource = row.datasource
  form.sql_text = row.sql_text
  form.paramRows = Object.entries(row.params ?? {}).map(([key, value]) => ({
    key,
    value: String(value),
  }))
  const sched = row.schedule as Record<string, unknown> | null
  if (sched && sched.type === 'interval') {
    form.schedType = 'interval'
    form.intervalWeeks = sched.weeks != null ? String(sched.weeks) : ''
    form.intervalDays = sched.days != null ? String(sched.days) : ''
    form.intervalHours = sched.hours != null ? String(sched.hours) : ''
    form.intervalMinutes = sched.minutes != null ? String(sched.minutes) : ''
    form.intervalSeconds = sched.seconds != null ? String(sched.seconds) : ''
  } else if (sched && sched.type === 'date') {
    form.schedType = 'date'
    form.runAt = String(sched.run_at ?? '') || null
  } else if (sched && sched.type === 'cron') {
    form.schedType = 'cron'
    const c = sched.cron
    form.cron = Array.isArray(c) ? c.join('\n') : String(c ?? '')
  } else {
    form.schedType = 'cron'
    form.cron = row.cron ?? ''
  }
  form.timeout = row.timeout_seconds
  form.retries = row.retries
  form.retry_delay = row.retry_delay
  form.enabled = row.enabled
  formOpen.value = true
}

function closeForm(): void {
  formOpen.value = false
  editing.value = null
}

function addParamRow(): void {
  form.paramRows.push({ key: '', value: '' })
}

function removeParamRow(index: number): void {
  form.paramRows.splice(index, 1)
}

function validateForm(): string | null {
  if (!editing.value && !form.id.trim()) return t('uitasks.idRequired')
  if (!editing.value && !/^[A-Za-z_][A-Za-z0-9_]*$/.test(form.id.trim())) {
    return t('uitasks.idInvalid')
  }
  if (!form.name.trim()) return t('uitasks.nameRequired')
  if (!form.datasource) return t('uitasks.datasourceRequired')
  if (!form.sql_text.trim()) return t('uitasks.sqlTextRequired')
  for (const row of form.paramRows) {
    if (!row.key.trim()) return t('uitasks.paramKeyRequired')
  }
  if (form.schedType === 'interval' && !buildSchedule()) return t('uitasks.intervalRequired')
  if (form.schedType === 'date' && !form.runAt) return t('uitasks.runAtRequired')
  for (const value of [form.timeout, form.retries, form.retry_delay]) {
    if (value !== null && !(Number.isFinite(value) && value >= 0)) return t('uitasks.numberInvalid')
  }
  return null
}

function buildParams(): Record<string, string> | null {
  const params: Record<string, string> = {}
  for (const row of form.paramRows) {
    if (row.key.trim()) params[row.key.trim()] = row.value
  }
  return Object.keys(params).length ? params : null
}

/** 组装 schedule 字段：仅 interval / date 走 schedule（后端与 cron 二选一），cron 沿用旧字段 */
function buildSchedule(): Record<string, unknown> | null {
  if (form.schedType === 'interval') {
    const pairs: [string, string][] = [
      ['weeks', form.intervalWeeks],
      ['days', form.intervalDays],
      ['hours', form.intervalHours],
      ['minutes', form.intervalMinutes],
      ['seconds', form.intervalSeconds],
    ]
    const fields: Record<string, number> = {}
    for (const [key, raw] of pairs) {
      const text = String(raw ?? '').trim()
      if (!text) continue
      const value = Number(text)
      if (Number.isFinite(value) && value > 0) fields[key] = value
    }
    return Object.keys(fields).length ? { type: 'interval', ...fields } : null
  }
  if (form.schedType === 'date') {
    return form.runAt ? { type: 'date', run_at: form.runAt } : null
  }
  return null
}

/** 列表「调度」列文案：cron 串 / interval 摘要 / date 时点 */
function schedText(row: UiPipeline): string {
  const sched = row.schedule as Record<string, unknown> | null
  if (sched && sched.type === 'interval') {
    const units: [string, string][] = [
      ['weeks', 'w'],
      ['days', 'd'],
      ['hours', 'h'],
      ['minutes', 'm'],
      ['seconds', 's'],
    ]
    const text = units
      .filter(([key]) => Number(sched[key]) > 0)
      .map(([key, unit]) => `${sched[key]}${unit}`)
      .join(' ')
    return text ? `interval ${text}` : ''
  }
  if (sched && sched.type === 'date') return formatDateTime(String(sched.run_at ?? ''))
  if (sched && sched.type === 'cron') {
    const c = sched.cron
    return Array.isArray(c) ? c.join(' | ') : String(c ?? '')
  }
  return row.cron ? row.cron.replace(/\n/g, ' | ') : ''
}

async function submitForm(): Promise<void> {
  const problem = validateForm()
  if (problem) {
    toast.error(problem)
    return
  }
  submitting.value = true
  try {
    // schedule（interval/date）与 cron 互斥，后端校验二选一
    const useSchedule = form.schedType === 'interval' || form.schedType === 'date'
    const input = {
      id: editing.value ? undefined : form.id.trim(),
      name: form.name.trim(),
      description: form.description.trim() || null,
      task_type: form.task_type,
      sql_text: form.sql_text,
      params: buildParams(),
      datasource: form.datasource,
      cron: useSchedule ? null : form.cron.trim() || null,
      schedule: useSchedule ? buildSchedule() : null,
      timeout_seconds: form.timeout && form.timeout > 0 ? form.timeout : null,
      retries: Math.max(0, Math.trunc(form.retries ?? 0)),
      retry_delay: Math.max(0, form.retry_delay ?? 0),
      enabled: form.enabled,
    }
    if (editing.value) {
      await updateUiPipeline(editing.value.id, input)
      toast.success(t('uitasks.taskUpdated', { name: input.name }))
    } else {
      await createUiPipeline(input)
      toast.success(t('uitasks.taskCreated', { name: input.name }))
    }
    closeForm()
    await load()
  } catch (error) {
    toast.error((error as Error).message || t('uitasks.saveFailed'))
  } finally {
    submitting.value = false
  }
}

/* ---------------- 时间变量预览 ---------------- */

const previewOpen = ref(false)
const previewLoading = ref(false)
const previewScript = ref('')

async function openPreview(): Promise<void> {
  previewLoading.value = true
  previewOpen.value = true
  try {
    const result = await previewUiSql({
      task_type: form.task_type,
      sql_text: form.sql_text,
      params: buildParams(),
    })
    previewScript.value = result.script
  } catch (error) {
    previewOpen.value = false
    toast.error((error as Error).message || t('uitasks.previewFailed'))
  } finally {
    previewLoading.value = false
  }
}

/* ---------------- 补数 / 回填（弹窗抽为共享组件 BackfillModal） ---------------- */

const backfillTarget = ref<UiPipeline | null>(null)

function openBackfill(row: UiPipeline): void {
  backfillTarget.value = row
}

/* ---------------- 删除 ---------------- */

const deleteTarget = ref<UiPipeline | null>(null)
const deleting = ref(false)

function openDelete(row: UiPipeline): void {
  deleteTarget.value = row
}

function closeDelete(): void {
  deleteTarget.value = null
}

async function confirmDelete(): Promise<void> {
  const target = deleteTarget.value
  if (!target) return
  deleting.value = true
  try {
    await deleteUiPipeline(target.id)
    toast.success(t('uitasks.taskDeleted', { name: target.name }))
    closeDelete()
    await load()
  } catch (error) {
    toast.error((error as Error).message || t('uitasks.deleteFailed'))
  } finally {
    deleting.value = false
  }
}
</script>

<template>
  <div>
    <PageHeader
      :title="t('uitasks.title')"
      :subtitle="t('uitasks.subtitle')"
    >
      <template #actions>
        <Btn size="sm" variant="primary" @click="openCreate">{{ t('uitasks.createTask') }}</Btn>
      </template>
    </PageHeader>

    <Card :padded="false">
      <div v-if="loading" class="page-loading">
        <Spinner :size="15" /> {{ t('uitasks.loading') }}
      </div>
      <Empty
        v-else-if="loadError"
        :title="t('uitasks.loadFailed')"
        :description="loadError"
      >
        <Btn size="sm" @click="load">{{ t('common.retry') }}</Btn>
      </Empty>
      <Empty
        v-else-if="!rows.length"
        :title="t('uitasks.emptyTitle')"
        :description="t('uitasks.emptyDesc')"
      >
        <Btn size="sm" variant="primary" @click="openCreate">{{ t('uitasks.createTask') }}</Btn>
      </Empty>
      <div v-else class="table-scroll">
        <table class="task-table">
          <thead>
            <tr>
              <th>{{ t('uitasks.colTask') }}</th>
              <th class="col-type">{{ t('uitasks.colType') }}</th>
              <th>{{ t('uitasks.colDatasource') }}</th>
              <th class="col-cron">{{ t('uitasks.colCron') }}</th>
              <th class="col-retry">{{ t('uitasks.colRetry') }}</th>
              <th class="col-enabled">{{ t('uitasks.colEnabled') }}</th>
              <th class="col-updated">{{ t('uitasks.colUpdated') }}</th>
              <th class="col-actions">{{ t('notifications.colActions') }}</th>
            </tr>
          </thead>
          <tbody>
            <tr v-for="row in rows" :key="row.id" class="task-row">
              <td>
                <button type="button" class="task-name" :title="row.registered ? t('uitasks.openDetail') : t('uitasks.notRegistered')" @click="openDetail(row)">
                  {{ row.name }}
                  <code class="task-id">{{ row.id }}</code>
                </button>
                <div v-if="!row.registered" class="task-unregistered">{{ t('uitasks.notRegistered') }}</div>
                <div v-if="row.description" class="task-desc">{{ row.description }}</div>
              </td>
              <td>
                <span class="fd-tag" :class="row.task_type === 'procedure' ? 'fd-tag--info' : 'fd-tag--neutral'">
                  {{ row.task_type === 'procedure' ? t('uitasks.typeProcedure') : t('uitasks.typeSql') }}
                </span>
              </td>
              <td><code class="task-ds">{{ row.datasource }}</code></td>
              <td class="col-cron">
                <code v-if="schedText(row)" class="task-cron" :title="schedText(row)">{{ schedText(row) }}</code>
                <span v-else class="task-dim">{{ t('uitasks.manualOnly') }}</span>
              </td>
              <td class="col-retry">
                <span v-if="row.retries > 0" class="task-retry">
                  {{ row.retries }} × {{ row.retry_delay }}s
                </span>
                <span v-else class="task-dim">—</span>
              </td>
              <td>
                <ToggleSwitch
                  :model-value="row.enabled"
                  :disabled="togglingId === row.id"
                  @update:model-value="(value: boolean) => onToggle(row, value)"
                />
              </td>
              <td class="col-updated">{{ formatDateTime(row.updated_at) }}</td>
              <td>
                <span class="row-actions">
                  <Btn size="sm" @click="openEdit(row)">{{ t('common.edit') }}</Btn>
                  <Btn size="sm" :disabled="!row.enabled || !row.registered" @click="openBackfill(row)">
                    {{ t('uitasks.backfillBtn') }}
                  </Btn>
                  <Btn size="sm" variant="danger" @click="openDelete(row)">{{ t('common.delete') }}</Btn>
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
      :title="editing ? t('uitasks.editTask') : t('uitasks.createTask')"
      width="720px"
      @close="closeForm"
    >
      <div class="form">
        <div class="form__grid">
          <label class="form__field">
            <span class="form__label">{{ t('uitasks.fieldId') }} <span v-if="!editing" class="form__star">*</span></span>
            <input
              v-model="form.id"
              class="fd-input fd-input--mono form-input"
              type="text"
              :disabled="!!editing"
              placeholder="daily_report"
            />
            <span class="form__hint">{{ t('uitasks.idHint') }}</span>
          </label>

          <label class="form__field">
            <span class="form__label">{{ t('uitasks.fieldName') }} <span class="form__star">*</span></span>
            <input v-model="form.name" class="fd-input form-input" type="text" :placeholder="t('uitasks.namePlaceholder')" />
          </label>
        </div>

        <label class="form__field">
          <span class="form__label">{{ t('uitasks.fieldDescription') }}</span>
          <input v-model="form.description" class="fd-input form-input" type="text" />
        </label>

        <div class="form__grid">
          <div class="form__field">
            <span class="form__label">{{ t('uitasks.fieldType') }}</span>
            <div class="type-checks">
              <label class="type-check" :class="{ 'type-check--checked': form.task_type === 'sql' }">
                <input v-model="form.task_type" type="radio" value="sql" />
                <span class="fd-tag fd-tag--neutral">{{ t('uitasks.typeSql') }}</span>
              </label>
              <label class="type-check" :class="{ 'type-check--checked': form.task_type === 'procedure' }">
                <input v-model="form.task_type" type="radio" value="procedure" />
                <span class="fd-tag fd-tag--info">{{ t('uitasks.typeProcedure') }}</span>
              </label>
            </div>
          </div>

          <label class="form__field">
            <span class="form__label">{{ t('uitasks.fieldDatasource') }} <span class="form__star">*</span></span>
            <select
              v-model="form.datasource"
              class="fd-input form-input"
              @change="onDatasourceChange"
            >
              <option v-if="!datasources.length" value="">{{ t('uitasks.noDatasources') }}</option>
              <option
                v-for="ds in datasources"
                :key="ds.name"
                :value="ds.name"
              >{{ ds.name }}{{ ds.driver_installed === false ? t('uitasks.driverMissingTag') : '' }}</option>
            </select>
            <p v-if="driverWarn" class="form__hint form__hint--warn">{{ driverWarn }}</p>
            <div class="ds-test">
              <Btn
                size="sm"
                :disabled="!form.datasource"
                :loading="testingDs"
                @click="testDatasource"
              >{{ t('uitasks.testConnBtn') }}</Btn>
              <span
                v-if="dsTestResult"
                class="ds-test__badge"
                :class="dsTestResult.ok ? 'ds-test__badge--ok' : 'ds-test__badge--fail'"
              >{{ dsTestResult.ok ? t('uitasks.testOk', { ms: dsTestResult.elapsed_ms }) : t('uitasks.testFail') }}</span>
            </div>
            <p v-if="dsTestError" class="form__hint form__hint--warn">{{ dsTestError }}</p>
            <span class="form__hint">{{ t('uitasks.datasourceHint') }}</span>
          </label>
        </div>

        <label class="form__field">
          <span class="form__label">
            {{ form.task_type === 'procedure' ? t('uitasks.fieldProcedureName') : t('uitasks.fieldSqlText') }}
            <span class="form__star">*</span>
          </span>
          <textarea
            v-model="form.sql_text"
            class="fd-input form-textarea"
            rows="10"
            spellcheck="false"
            :placeholder="form.task_type === 'procedure' ? 'dbo.usp_生成呆滞品数据表' : t('uitasks.sqlPlaceholder')"
          />
          <span v-if="form.task_type === 'sql'" class="form__hint" v-html="t('uitasks.varsHint')"></span>
          <span v-else class="form__hint">{{ t('uitasks.procedureHint') }}</span>
        </label>

        <div v-if="form.task_type === 'procedure'" class="form__field">
          <span class="form__label">{{ t('uitasks.fieldParams') }}</span>
          <div v-for="(row, index) in form.paramRows" :key="index" class="param-row">
            <input v-model="row.key" class="fd-input fd-input--mono param-row__key" type="text" placeholder="@数据日期" />
            <input v-model="row.value" class="fd-input fd-input--mono param-row__value" type="text" placeholder="${data_date} 或固定值" />
            <Btn size="sm" variant="danger" @click="removeParamRow(index)">×</Btn>
          </div>
          <div>
            <Btn size="sm" @click="addParamRow">{{ t('uitasks.addParam') }}</Btn>
          </div>
          <span class="form__hint">{{ t('uitasks.paramsHint') }}</span>
        </div>

        <!-- 调度：类型选择 + 按类型切换编辑器（cron 多时刻 / 固定间隔 / 一次性），仅手动不配 -->
        <div class="form__field">
          <span class="form__label">{{ t('uitasks.schedType') }}</span>
          <div class="type-checks">
            <label class="type-check" :class="{ 'type-check--checked': form.schedType === 'none' }">
              <input v-model="form.schedType" type="radio" value="none" />
              <span class="fd-tag fd-tag--neutral">{{ t('uitasks.schedNone') }}</span>
            </label>
            <label class="type-check" :class="{ 'type-check--checked': form.schedType === 'cron' }">
              <input v-model="form.schedType" type="radio" value="cron" />
              <span class="fd-tag fd-tag--neutral">{{ t('uitasks.schedCron') }}</span>
            </label>
            <label class="type-check" :class="{ 'type-check--checked': form.schedType === 'interval' }">
              <input v-model="form.schedType" type="radio" value="interval" />
              <span class="fd-tag fd-tag--info">{{ t('uitasks.schedInterval') }}</span>
            </label>
            <label class="type-check" :class="{ 'type-check--checked': form.schedType === 'date' }">
              <input v-model="form.schedType" type="radio" value="date" />
              <span class="fd-tag fd-tag--warning">{{ t('uitasks.schedDate') }}</span>
            </label>
          </div>
        </div>

        <label v-if="form.schedType === 'cron'" class="form__field">
          <span class="form__label">{{ t('uitasks.fieldCron') }}</span>
          <textarea v-model="form.cron" class="fd-input fd-input--mono form-textarea form-textarea--short" rows="2" placeholder="0 7 * * *"></textarea>
          <span class="form__hint">{{ t('uitasks.cronHint') }}</span>
        </label>

        <div v-if="form.schedType === 'interval'" class="form__field">
          <span class="form__label">{{ t('uitasks.fieldInterval') }}</span>
          <div class="interval-row">
            <label class="interval-unit">
              <input v-model="form.intervalWeeks" class="fd-input form-input" type="number" min="0" placeholder="0" />
              <span>{{ t('uitasks.unitWeek') }}</span>
            </label>
            <label class="interval-unit">
              <input v-model="form.intervalDays" class="fd-input form-input" type="number" min="0" placeholder="0" />
              <span>{{ t('uitasks.unitDay') }}</span>
            </label>
            <label class="interval-unit">
              <input v-model="form.intervalHours" class="fd-input form-input" type="number" min="0" placeholder="0" />
              <span>{{ t('uitasks.unitHour') }}</span>
            </label>
            <label class="interval-unit">
              <input v-model="form.intervalMinutes" class="fd-input form-input" type="number" min="0" placeholder="0" />
              <span>{{ t('uitasks.unitMinute') }}</span>
            </label>
            <label class="interval-unit">
              <input v-model="form.intervalSeconds" class="fd-input form-input" type="number" min="0" placeholder="0" />
              <span>{{ t('uitasks.unitSecond') }}</span>
            </label>
          </div>
          <span class="form__hint">{{ t('uitasks.intervalHint') }}</span>
        </div>

        <div v-if="form.schedType === 'date'" class="form__field">
          <span class="form__label">{{ t('uitasks.fieldRunAt') }}</span>
          <DatePickerField v-model="form.runAt" type="datetime" class="form-input" />
          <span class="form__hint">{{ t('uitasks.runAtHint') }}</span>
        </div>

        <div class="form__grid form__grid--2">
          <label class="form__field">
            <span class="form__label">{{ t('uitasks.fieldTimeout') }}</span>
            <input v-model="form.timeout" class="fd-input form-input" type="number" min="0" :placeholder="t('uitasks.noLimit')" />
          </label>

          <div class="form__grid form__grid--2 form__grid--flush">
            <label class="form__field">
              <span class="form__label">{{ t('uitasks.fieldRetries') }}</span>
              <input v-model="form.retries" class="fd-input form-input" type="number" min="0" />
            </label>
            <label class="form__field">
              <span class="form__label">{{ t('uitasks.fieldRetryDelay') }}</span>
              <input v-model="form.retry_delay" class="fd-input form-input" type="number" min="0" step="0.1" />
            </label>
          </div>
        </div>

        <div class="form__field form__field--row">
          <span class="form__label">{{ t('uitasks.fieldEnabled') }}</span>
          <ToggleSwitch v-model="form.enabled" />
        </div>
      </div>

      <template #footer>
        <Btn size="sm" class="footer-preview" :disabled="submitting" @click="openPreview">
          {{ t('uitasks.previewBtn') }}
        </Btn>
        <span class="footer-spacer"></span>
        <Btn size="sm" @click="closeForm">{{ t('common.cancel') }}</Btn>
        <Btn size="sm" variant="primary" :loading="submitting" @click="submitForm">
          {{ editing ? t('notifications.saveChanges') : t('uitasks.createTask') }}
        </Btn>
      </template>
    </Modal>

    <!-- ======== 变量渲染预览 Modal ======== -->
    <Modal :open="previewOpen" :title="t('uitasks.previewTitle')" width="680px" @close="previewOpen = false">
      <div v-if="previewLoading" class="page-loading"><Spinner :size="15" /> {{ t('common.loading') }}</div>
      <pre v-else class="preview-script"><code>{{ previewScript }}</code></pre>
      <p class="preview-hint">{{ t('uitasks.previewHint') }}</p>
    </Modal>

    <!-- ======== 补数 / 回填 Modal（共享组件） ======== -->
    <BackfillModal
      :open="backfillTarget !== null"
      :pipeline-id="backfillTarget?.id ?? ''"
      :pipeline-name="backfillTarget?.name ?? ''"
      @close="backfillTarget = null"
    />

    <!-- ======== 删除确认 Modal ======== -->
    <Modal :open="deleteTarget !== null" :title="t('uitasks.deleteTitle')" width="440px" @close="closeDelete">
      <p class="delete-text">
        {{ t('uitasks.deleteConfirmPrefix') }}<strong>{{ deleteTarget?.name }}</strong>{{ t('uitasks.deleteConfirmSuffix') }}
      </p>
      <template #footer>
        <Btn size="sm" @click="closeDelete">{{ t('common.cancel') }}</Btn>
        <Btn size="sm" variant="danger" :loading="deleting" @click="confirmDelete">
          {{ t('notifications.confirmDelete') }}
        </Btn>
      </template>
    </Modal>
  </div>
</template>

<style scoped>
/* page-loading 在 styles/shared.css */

.table-scroll {
  overflow-x: auto;
}

.task-table {
  table-layout: fixed;
  min-width: 1020px;
}

.col-type {
  width: 92px;
}

.col-cron {
  width: 170px;
}

.col-retry {
  width: 96px;
}

.col-enabled {
  width: 72px;
}

.col-updated {
  width: 150px;
}

.col-actions {
  width: 190px;
}

.task-name {
  display: inline-flex;
  align-items: baseline;
  gap: 8px;
  padding: 0;
  border: none;
  background: none;
  font-weight: 600;
  font-size: 13px;
  color: var(--text-strong);
  cursor: pointer;
  text-align: left;
}

.task-name:hover {
  color: var(--accent);
}

.task-id {
  font-family: var(--font-mono);
  font-size: 11px;
  font-weight: 400;
  color: var(--text-faint);
}

.task-unregistered {
  margin-top: 2px;
  font-size: 11px;
  color: var(--warning);
}

.task-desc {
  margin-top: 2px;
  font-size: 11.5px;
  color: var(--text-muted);
  max-width: 260px;
  white-space: nowrap;
  overflow: hidden;
  text-overflow: ellipsis;
}

.task-ds,
.task-cron {
  font-family: var(--font-mono);
  font-size: 11.5px;
  color: var(--info);
  word-break: break-all;
}

.task-dim {
  color: var(--text-faint);
  font-size: 12px;
}

.task-retry {
  font-family: var(--font-mono);
  font-size: 12px;
  color: var(--text);
}

.row-actions {
  display: inline-flex;
  gap: 6px;
  flex-wrap: wrap;
}

/* ---------------- 表单 ---------------- */

.form {
  display: flex;
  flex-direction: column;
  gap: 14px;
}

.form__grid {
  display: grid;
  grid-template-columns: 1fr 1fr;
  gap: 12px;
}

.form__grid--3 {
  grid-template-columns: 1.4fr 0.8fr 1.2fr;
}

.form__grid--2 {
  grid-template-columns: 1fr 1fr;
}

.form__grid--flush {
  gap: 8px;
}

.form__field {
  display: flex;
  flex-direction: column;
  gap: 5px;
  min-width: 0;
}

.form__field--row {
  flex-direction: row;
  align-items: center;
  gap: 12px;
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

.form__hint--warn {
  color: var(--warning);
}

/* 数据源连通性测试：按钮 + 结果徽标 */
.ds-test {
  display: flex;
  align-items: center;
  gap: 8px;
  flex-wrap: wrap;
}

.ds-test__badge {
  font-size: 12px;
  white-space: nowrap;
}

.ds-test__badge--ok {
  color: var(--success);
}

.ds-test__badge--fail {
  color: var(--danger);
}

.form-input,
.form-textarea {
  width: 100%;
}

.form-textarea {
  font-family: var(--font-mono);
  font-size: 12.5px;
  line-height: 1.6;
  resize: vertical;
}

.form-textarea--short {
  resize: none;
}

.type-checks,
.type-check {
  display: flex;
  gap: 8px;
}

.type-check {
  align-items: center;
  cursor: pointer;
  padding: 4px 8px;
  border: 1px solid transparent;
  border-radius: var(--radius-sm);
  transition: var(--transition-fast);
}

.type-check input {
  accent-color: var(--accent);
}

.type-check--checked {
  border-color: var(--accent-line);
  background: var(--accent-soft);
}

/* 固定间隔：单位输入行 */
.interval-row {
  display: flex;
  gap: 8px;
  flex-wrap: wrap;
}

.interval-unit {
  display: flex;
  align-items: center;
  gap: 6px;
  flex: 1;
  min-width: 0;
}

.interval-unit .form-input {
  width: 100%;
}

.interval-unit > span {
  flex: none;
  font-size: 12px;
  color: var(--text-muted);
}

.param-row {
  display: grid;
  grid-template-columns: minmax(0, 1fr) minmax(0, 1.6fr) auto;
  gap: 8px;
  align-items: center;
}

.param-row__key,
.param-row__value {
  font-size: 12px;
}

/* footer：预览按钮靠左，其余靠右 */
.footer-preview {
  margin-right: auto;
}

.footer-spacer {
  flex: none;
}

/* ---------------- 预览 ---------------- */

.preview-script {
  margin: 0;
  max-height: 380px;
  overflow: auto;
  padding: 12px;
  border: 1px solid var(--border);
  border-radius: var(--radius-sm);
  background: var(--surface-2);
  font-family: var(--font-mono);
  font-size: 12px;
  line-height: 1.6;
  white-space: pre;
  color: var(--text);
}

.preview-hint {
  margin-top: 10px;
  font-size: 11.5px;
  color: var(--text-faint);
}

/* ---------------- 删除 ---------------- */

.delete-text {
  font-size: 13px;
  line-height: 1.7;
  color: var(--text);
}
</style>
