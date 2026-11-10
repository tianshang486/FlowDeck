<script setup lang="ts">
/* ============================================================
   NotificationsView：通知规则（路由 /notifications）
   - 规则表格：事件 chips / 匹配流水线 / 投递目标（webhook 地址或邮件收件人）/
     模板 / 启用开关
   - 新建/编辑 Modal + 删除确认 Modal，操作后 Toast + 刷新
   ============================================================ */
import { computed, onMounted, reactive, ref } from 'vue'
import { useI18n } from 'vue-i18n'
import {
  createNotificationRule,
  deleteNotificationRule,
  getNotificationRules,
  getSystemSettings,
  getWebhookRobots,
  updateNotificationRule,
} from '../api/client'
import type { NotificationRule, NotificationRuleInput, WebhookRobot } from '../api/types'
import { useAppStore } from '../stores/app'
import { useToast } from '../components/Toast'
import PageHeader from '../components/PageHeader.vue'
import Card from '../components/Card.vue'
import Empty from '../components/Empty.vue'
import Modal from '../components/Modal.vue'
import Btn from '../components/Btn.vue'
import Spinner from '../components/Spinner.vue'
import ToggleSwitch from '../components/notifications/ToggleSwitch.vue'

const appStore = useAppStore()
const toast = useToast()
const { t } = useI18n()

/* ---------------- SMTP 门控：email 渠道仅在设置页启用后可选 ---------------- */

/** null = 未知（加载中）；true = SMTP 已启用；false = 未启用（email 选项禁用） */
const smtpReady = ref<boolean | null>(null)

async function loadSmtpState(): Promise<void> {
  try {
    const s = await getSystemSettings()
    smtpReady.value = s.smtp.enabled && !!s.smtp.host
  } catch {
    smtpReady.value = null
  }
}

/* ---------------- 事件 / 模板标签（label 走词表，tone 静态） ---------------- */

type EventTone = 'danger' | 'success' | 'warning' | 'info'

const EVENT_TONES: Record<string, EventTone> = {
  failed: 'danger',
  succeeded: 'success',
  timeout: 'warning',
  missed: 'info',
  skipped: 'info',
  alert: 'warning',
}

const EVENT_ORDER = ['failed', 'alert', 'succeeded', 'skipped', 'timeout', 'missed']

const EVENT_LABEL_KEYS: Record<string, string> = {
  failed: 'notifications.eventFailed',
  succeeded: 'notifications.eventSucceeded',
  timeout: 'notifications.eventTimeout',
  missed: 'notifications.eventMissed',
  skipped: 'notifications.eventSkipped',
  alert: 'notifications.eventAlert',
}

const TEMPLATE_LABEL_KEYS: Record<string, string> = {
  json: 'notifications.templateJson',
  wecom_text: 'notifications.templateWecomText',
  wecom_markdown: 'notifications.templateWecomMarkdown',
}

/** 事件显示名（未知事件回退原值） */
function eventLabel(event: string): string {
  const key = EVENT_LABEL_KEYS[event]
  return key ? t(key) : event
}

/** 模板显示名（未知模板回退原值） */
function templateLabel(template: string): string {
  const key = TEMPLATE_LABEL_KEYS[template]
  return key ? t(key) : template
}

/* ---------------- 列表 ---------------- */

const rules = ref<NotificationRule[]>([])
const loading = ref(true)
const loadError = ref<string | null>(null)

async function load(): Promise<void> {
  loading.value = true
  loadError.value = null
  appStore.begin()
  try {
    const data = await getNotificationRules()
    rules.value = data.rules
  } catch (error) {
    loadError.value = (error as Error).message || t('notifications.loadFailed')
  } finally {
    loading.value = false
    appStore.end()
  }
}

onMounted(() => {
  void load()
  void loadSmtpState()
  // 机器人注册表：加载失败不影响主流程（下拉不出现，仍可手输地址）
  void getWebhookRobots()
    .then((data) => { robots.value = data.robots })
    .catch(() => { robots.value = [] })
})

/* ---------------- 机器人注册表（可选快捷填充，手动输入保留） ---------------- */

const robots = ref<WebhookRobot[]>([])

/** 当前 webhook_url 是否命中某个已注册机器人（控制下拉回显） */
const selectedRobotName = computed(
  () => robots.value.find((r) => r.url === form.webhook_url)?.name ?? '',
)

function onPickRobot(name: string): void {
  const robot = robots.value.find((r) => r.name === name)
  if (robot) form.webhook_url = robot.url
}

/* ---------------- 启用开关 ---------------- */

const togglingId = ref<number | null>(null)

async function onToggle(rule: NotificationRule, value: boolean): Promise<void> {
  if (rule.id === null) return
  togglingId.value = rule.id
  try {
    await updateNotificationRule(rule.id, toInput(rule, value))
    toast.success(t(value ? 'notifications.ruleEnabled' : 'notifications.ruleDisabled', { name: rule.name }))
    await load()
  } catch (error) {
    toast.error((error as Error).message || t('notifications.toggleFailed'))
  } finally {
    togglingId.value = null
  }
}

function toInput(rule: NotificationRule, enabled: boolean): NotificationRuleInput {
  return {
    name: rule.name,
    events: rule.events,
    pipeline_pattern: rule.pipeline_pattern,
    webhook_url: rule.webhook_url,
    template: rule.template,
    mentioned_list: rule.mentioned_list ?? [],
    channel: rule.channel ?? 'webhook',
    recipients: rule.recipients ?? [],
    enabled,
  }
}

/* ---------------- 新建 / 编辑 ---------------- */

interface RuleFormState {
  name: string
  events: string[]
  pipeline_pattern: string
  webhook_url: string
  template: string
  mentioned_list: string[]
  channel: 'webhook' | 'email'
  recipients: string[]
  enabled: boolean
}

const formOpen = ref(false)
const editing = ref<NotificationRule | null>(null)
const submitting = ref(false)

const form = reactive<RuleFormState>({
  name: '',
  events: ['failed'],
  pipeline_pattern: '',
  webhook_url: '',
  template: 'json',
  mentioned_list: [],
  channel: 'webhook',
  recipients: [],
  enabled: true,
})

/** @ 名单输入框（逗号分隔的 userid，输入兼容顿号/空格，仅 wecom 模板展示） */
const mentionedInput = computed({
  get: () => form.mentioned_list.join(', '),
  set: (raw: string) => {
    form.mentioned_list = raw
      .split(/[,，、;；\s]+/)
      .map((item) => item.trim())
      .filter(Boolean)
  },
})

/** 收件人输入框（逗号分隔的邮箱地址，仅 email 渠道展示） */
const recipientsInput = computed({
  get: () => form.recipients.join(', '),
  set: (raw: string) => {
    form.recipients = raw
      .split(/[,，、;；\s]+/)
      .map((item) => item.trim())
      .filter(Boolean)
  },
})

const EMAIL_RE = /^[^@\s]+@[^@\s]+\.[^@\s]+$/

function openCreate(): void {
  editing.value = null
  form.name = ''
  form.events = ['failed']
  form.pipeline_pattern = ''
  form.webhook_url = ''
  form.template = 'json'
  form.mentioned_list = []
  form.channel = 'webhook'
  form.recipients = []
  form.enabled = true
  formOpen.value = true
}

function openEdit(rule: NotificationRule): void {
  editing.value = rule
  form.name = rule.name
  form.events = rule.events.slice()
  form.pipeline_pattern = rule.pipeline_pattern
  form.webhook_url = rule.webhook_url
  form.template = rule.template
  form.mentioned_list = (rule.mentioned_list ?? []).slice()
  form.channel = rule.channel ?? 'webhook'
  form.recipients = (rule.recipients ?? []).slice()
  form.enabled = rule.enabled
  formOpen.value = true
}

function closeForm(): void {
  formOpen.value = false
  editing.value = null
}

function toggleEvent(event: string): void {
  const index = form.events.indexOf(event)
  if (index === -1) form.events.push(event)
  else form.events.splice(index, 1)
}

function validateForm(): string | null {
  if (!form.name.trim()) return t('notifications.nameRequired')
  if (form.events.length === 0) return t('notifications.eventsRequired')
  if (form.channel === 'email') {
    if (!form.recipients.length) return t('notifications.recipientsRequired')
    const bad = form.recipients.find((r) => !EMAIL_RE.test(r))
    if (bad) return t('notifications.recipientInvalid', { address: bad })
    return null
  }
  if (!form.webhook_url.trim()) return t('notifications.webhookRequired')
  if (!/^https?:\/\//i.test(form.webhook_url.trim())) {
    return t('notifications.webhookInvalid')
  }
  return null
}

async function submitForm(): Promise<void> {
  const problem = validateForm()
  if (problem) {
    toast.error(problem)
    return
  }
  submitting.value = true
  try {
    const input: NotificationRuleInput = {
      name: form.name.trim(),
      events: form.events,
      pipeline_pattern: form.pipeline_pattern.trim(),
      webhook_url: form.channel === 'email' ? '' : form.webhook_url.trim(),
      template: form.template,
      mentioned_list: form.mentioned_list,
      channel: form.channel,
      recipients: form.channel === 'email' ? form.recipients : [],
      enabled: form.enabled,
    }
    if (editing.value && editing.value.id !== null) {
      await updateNotificationRule(editing.value.id, input)
      toast.success(t('notifications.ruleUpdated', { name: input.name }))
    } else {
      await createNotificationRule(input)
      toast.success(t('notifications.ruleCreated', { name: input.name }))
    }
    closeForm()
    await load()
  } catch (error) {
    toast.error((error as Error).message || t('notifications.saveFailed'))
  } finally {
    submitting.value = false
  }
}

/* ---------------- 删除（确认） ---------------- */

const deleteTarget = ref<NotificationRule | null>(null)
const deleting = ref(false)

function openDelete(rule: NotificationRule): void {
  deleteTarget.value = rule
}

function closeDelete(): void {
  deleteTarget.value = null
}

async function confirmDelete(): Promise<void> {
  const target = deleteTarget.value
  if (!target || target.id === null) return
  deleting.value = true
  try {
    await deleteNotificationRule(target.id)
    toast.success(t('notifications.ruleDeleted', { name: target.name }))
    closeDelete()
    await load()
  } catch (error) {
    toast.error((error as Error).message || t('notifications.deleteFailed'))
  } finally {
    deleting.value = false
  }
}
</script>

<template>
  <div>
    <PageHeader
      :title="t('notifications.title')"
      :subtitle="t('notifications.subtitle')"
    >
      <template #actions>
        <Btn size="sm" variant="primary" @click="openCreate">{{ t('notifications.createRule') }}</Btn>
      </template>
    </PageHeader>

    <Card :padded="false">
      <div v-if="loading" class="page-loading">
        <Spinner :size="15" /> {{ t('notifications.loadingRules') }}
      </div>
      <Empty
        v-else-if="loadError"
        :title="t('notifications.loadFailed')"
        :description="loadError"
      >
        <Btn size="sm" @click="load">{{ t('common.retry') }}</Btn>
      </Empty>
      <Empty
        v-else-if="!rules.length"
        :title="t('notifications.emptyTitle')"
        :description="t('notifications.emptyDesc')"
      >
        <Btn size="sm" variant="primary" @click="openCreate">{{ t('notifications.createRule') }}</Btn>
      </Empty>
      <div v-else class="table-scroll">
        <table class="rules-table">
          <thead>
            <tr>
              <th class="col-name">{{ t('notifications.colName') }}</th>
              <th>{{ t('notifications.colEvents') }}</th>
              <th>{{ t('notifications.colPipeline') }}</th>
              <th class="col-webhook">{{ t('notifications.colWebhook') }}</th>
              <th class="col-template">{{ t('notifications.colTemplate') }}</th>
              <th class="col-enabled">{{ t('notifications.colEnabled') }}</th>
              <th class="col-actions">{{ t('notifications.colActions') }}</th>
            </tr>
          </thead>
          <tbody>
            <tr v-for="rule in rules" :key="rule.id ?? rule.name" class="rule-row">
              <td>
                <span class="rule-name" :class="{ 'rule-name--off': !rule.enabled }">
                  {{ rule.name }}
                </span>
              </td>
              <td>
                <div class="chips">
                  <span
                    v-for="event in rule.events"
                    :key="event"
                    class="fd-tag"
                    :class="`fd-tag--${EVENT_TONES[event] ?? 'neutral'}`"
                  >
                    {{ eventLabel(event) }}
                  </span>
                  <span v-if="!rule.events.length" class="rule-dim">—</span>
                </div>
              </td>
              <td>
                <code v-if="rule.pipeline_pattern" class="rule-pattern" :title="rule.pipeline_pattern">
                  {{ rule.pipeline_pattern }}
                </code>
                <span v-else class="rule-dim">{{ t('common.all') }}</span>
              </td>
              <td class="col-webhook">
                <template v-if="rule.channel === 'email'">
                  <span class="rule-webhook rule-webhook--email" :title="(rule.recipients ?? []).join(', ')">
                    ✉ {{ (rule.recipients ?? []).join(', ') }}
                  </span>
                </template>
                <span v-else class="rule-webhook" :title="rule.webhook_url">
                  {{ rule.webhook_url }}
                </span>
              </td>
              <td>
                <span class="rule-template">{{ templateLabel(rule.template) }}</span>
                <div v-if="rule.mentioned_list?.length" class="rule-mentioned">
                  @ {{ rule.mentioned_list.join(', ') }}
                </div>
              </td>
              <td>
                <ToggleSwitch
                  :model-value="rule.enabled"
                  :disabled="togglingId === rule.id"
                  @update:model-value="(value: boolean) => onToggle(rule, value)"
                />
              </td>
              <td>
                <span class="row-actions">
                  <Btn size="sm" @click="openEdit(rule)">{{ t('common.edit') }}</Btn>
                  <Btn size="sm" variant="danger" @click="openDelete(rule)">{{ t('common.delete') }}</Btn>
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
      :title="editing ? t('notifications.editRule') : t('notifications.createRule')"
      width="560px"
      @close="closeForm"
    >
      <div class="form">
        <label class="form__field">
          <span class="form__label">{{ t('notifications.colName') }} <span class="form__star">*</span></span>
          <input v-model="form.name" class="fd-input form-input" type="text" :placeholder="t('notifications.namePlaceholder')" />
        </label>

        <div class="form__field">
          <span class="form__label">{{ t('notifications.colEvents') }} <span class="form__star">*</span></span>
          <div class="event-checks">
            <label
              v-for="event in EVENT_ORDER"
              :key="event"
              class="event-check"
              :class="{ 'event-check--checked': form.events.includes(event) }"
            >
              <input
                type="checkbox"
                :checked="form.events.includes(event)"
                @change="toggleEvent(event)"
              />
              <span class="fd-tag" :class="`fd-tag--${EVENT_TONES[event]}`">
                {{ eventLabel(event) }}
              </span>
            </label>
          </div>
        </div>

        <label class="form__field">
          <span class="form__label">{{ t('notifications.colPipeline') }}</span>
          <input
            v-model="form.pipeline_pattern"
            class="fd-input fd-input--mono form-input"
            type="text"
            :placeholder="t('notifications.patternPlaceholder')"
          />
          <span class="form__hint">{{ t('notifications.patternHint') }}</span>
        </label>

        <div class="form__field">
          <span class="form__label">{{ t('notifications.fieldChannel') }}</span>
          <div class="channel-cards">
            <button
              type="button"
              class="channel-card"
              :class="{ 'channel-card--active': form.channel === 'webhook' }"
              @click="form.channel = 'webhook'"
            >
              <span class="channel-card__name">{{ t('notifications.channelWebhook') }}</span>
              <span class="channel-card__desc">{{ t('notifications.channelWebhookDesc') }}</span>
            </button>
            <button
              type="button"
              class="channel-card"
              :class="{ 'channel-card--active': form.channel === 'email', 'channel-card--disabled': smtpReady === false }"
              :disabled="smtpReady === false"
              @click="form.channel = 'email'"
            >
              <span class="channel-card__name">
                {{ t('notifications.channelEmail') }}
                <span v-if="smtpReady === false" class="channel-card__badge">{{ t('notifications.channelEmailOff') }}</span>
              </span>
              <span class="channel-card__desc">{{ t('notifications.channelEmailDesc') }}</span>
            </button>
          </div>
          <span v-if="smtpReady === false" class="form__hint">{{ t('notifications.channelEmailHint') }}</span>
        </div>

        <label v-if="form.channel === 'webhook'" class="form__field">
          <span class="form__label">{{ t('notifications.fieldWebhookUrl') }} <span class="form__star">*</span></span>
          <select
            v-if="robots.length"
            class="fd-input form-input"
            :value="selectedRobotName"
            @change="onPickRobot(($event.target as HTMLSelectElement).value)"
          >
            <option value="">{{ t('notifications.pickRobot') }}</option>
            <option v-for="robot in robots" :key="robot.id" :value="robot.name">
              {{ robot.name }}
            </option>
          </select>
          <input
            v-model="form.webhook_url"
            class="fd-input fd-input--mono form-input"
            type="text"
            placeholder="https://qyapi.weixin.qq.com/cgi-bin/webhook/send?key=…"
          />
        </label>

        <label v-if="form.channel === 'email'" class="form__field">
          <span class="form__label">{{ t('notifications.fieldRecipients') }} <span class="form__star">*</span></span>
          <input
            v-model="recipientsInput"
            class="fd-input fd-input--mono form-input"
            type="text"
            :placeholder="t('notifications.recipientsPlaceholder')"
          />
          <span class="form__hint">{{ t('notifications.recipientsHint') }}</span>
        </label>

        <template v-if="form.channel === 'webhook'">
          <label class="form__field">
            <span class="form__label">{{ t('notifications.fieldTemplate') }}</span>
            <select v-model="form.template" class="fd-input form-input">
              <option value="json">{{ templateLabel('json') }}</option>
              <option value="wecom_text">{{ templateLabel('wecom_text') }}</option>
              <option value="wecom_markdown">{{ templateLabel('wecom_markdown') }}</option>
            </select>
          </label>

          <label v-if="form.template !== 'json'" class="form__field">
            <span class="form__label">{{ t('notifications.fieldMentioned') }}</span>
            <input
              v-model="mentionedInput"
              class="fd-input fd-input--mono form-input"
              type="text"
              :placeholder="t('notifications.mentionedPlaceholder')"
            />
            <span class="form__hint">{{ t('notifications.mentionedHint') }}</span>
          </label>
        </template>

        <div class="form__field form__field--row">
          <span class="form__label">{{ t('notifications.fieldEnabled') }}</span>
          <ToggleSwitch v-model="form.enabled" />
        </div>
      </div>

      <template #footer>
        <Btn size="sm" @click="closeForm">{{ t('common.cancel') }}</Btn>
        <Btn size="sm" variant="primary" :loading="submitting" @click="submitForm">
          {{ editing ? t('notifications.saveChanges') : t('notifications.createRule') }}
        </Btn>
      </template>
    </Modal>

    <!-- ======== 删除确认 Modal ======== -->
    <Modal :open="deleteTarget !== null" :title="t('notifications.deleteRule')" width="440px" @close="closeDelete">
      <p class="delete-text">
        {{ t('notifications.deleteConfirmPrefix') }}<strong>{{ deleteTarget?.name }}</strong>{{ t('notifications.deleteConfirmSuffix') }}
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

.rules-table {
  width: 100%;
  table-layout: fixed;
  min-width: 980px;
}

.col-name {
  width: 150px;
}

.col-webhook {
  width: 210px;
}

.col-template {
  width: 110px;
}

.col-enabled {
  width: 72px;
}


.col-actions {
  width: 132px;
}

.rule-name {
  font-weight: 600;
  color: var(--text-strong);
  display: inline-block;
  max-width: 100%;
  white-space: nowrap;
  overflow: hidden;
  text-overflow: ellipsis;
  vertical-align: middle;
}

.rule-name--off {
  color: var(--text-faint);
  text-decoration: line-through;
  text-decoration-color: var(--text-faint);
}

/* 事件 chips */
.chips {
  display: flex;
  flex-wrap: wrap;
  gap: 5px;
}

/* 事件标签用 .fd-tag + fd-tag--* 变体（styles/shared.css） */

.rule-pattern {
  font-size: 12px;
  color: var(--info);
  display: inline-block;
  max-width: 100%;
  white-space: nowrap;
  overflow: hidden;
  text-overflow: ellipsis;
  vertical-align: middle;
}

.rule-dim {
  font-size: 12px;
  color: var(--text-faint);
}

.rule-webhook {
  display: block;
  font-family: var(--font-mono);
  font-size: 11.5px;
  color: var(--text-muted);
  white-space: nowrap;
  overflow: hidden;
  text-overflow: ellipsis;
}

.rule-webhook--email {
  color: var(--info);
}

/* 渠道选择卡片 */
.channel-cards {
  display: grid;
  grid-template-columns: 1fr 1fr;
  gap: 10px;
}

.channel-card {
  display: flex;
  flex-direction: column;
  gap: 4px;
  padding: 10px 12px;
  background: var(--surface-2);
  border: 1px solid var(--border);
  border-radius: var(--radius-md);
  cursor: pointer;
  text-align: left;
  transition:
    border-color var(--transition-fast),
    box-shadow var(--transition-fast);
}

.channel-card--active {
  border-color: var(--accent-line);
  box-shadow: var(--shadow-glow);
}

.channel-card--disabled {
  opacity: 0.5;
  cursor: not-allowed;
}

.channel-card__name {
  font-size: 13px;
  font-weight: 600;
  color: var(--text-strong);
  display: inline-flex;
  align-items: center;
  gap: 6px;
}

.channel-card__badge {
  font-size: 10.5px;
  font-weight: 400;
  color: var(--text-faint);
  border: 1px solid var(--border);
  border-radius: var(--radius-pill);
  padding: 0 6px;
}

.channel-card__desc {
  font-size: 11.5px;
  color: var(--text-muted);
}

.rule-template {
  font-size: 12.5px;
  color: var(--text);
  white-space: nowrap;
}

.rule-mentioned {
  margin-top: 2px;
  font-size: 11.5px;
  color: var(--text-secondary);
  white-space: nowrap;
}

/* ---------- 表单 ---------- */

.form {
  display: flex;
  flex-direction: column;
  gap: 16px;
}

.form__field {
  display: flex;
  flex-direction: column;
  gap: 6px;
}

.form__field--row {
  flex-direction: row;
  align-items: center;
  justify-content: space-between;
}

.form__label {
  font-size: 13px;
  font-weight: 500;
  color: var(--text-strong);
  letter-spacing: 0.02em;
}

.form__star {
  color: var(--accent);
}

.form__hint {
  font-size: 12px;
  color: var(--text-muted);
}

/* 边框/背景/focus 三件套在 .fd-input（styles/shared.css），此处只留宽度 */
.form-input {
  width: 100%;
}

/* 事件多选：checkbox 隐藏，chip 即选块 */
.event-checks {
  display: flex;
  flex-wrap: wrap;
  gap: 8px;
}

.event-check {
  cursor: pointer;
}

.event-check input {
  position: absolute;
  opacity: 0;
  pointer-events: none;
}

/* 事件 chip 用 fd-tag：未选中半透明，选中高亮 + ✓（选择器须随模板 fd-tag 同步） */
.event-check .fd-tag {
  padding: 4px 14px;
  opacity: 0.5;
  transition:
    opacity var(--transition-fast),
    box-shadow var(--transition-fast);
}

.event-check--checked .fd-tag {
  opacity: 1;
  box-shadow: var(--shadow-focus);
}

.event-check--checked .fd-tag::before {
  content: '✓ ';
  font-size: 10px;
}

.delete-text {
  font-size: 13.5px;
  line-height: 1.7;
  color: var(--text);
}

.delete-text strong {
  color: var(--danger);
}
</style>
