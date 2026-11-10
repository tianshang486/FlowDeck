<script setup lang="ts">
/* ============================================================
   NotifySettings：任务结果直发企业微信机器人
   - 执行成功后把本次结果按格式渲染成企微消息直接投递，
     与「通知规则」（run 级状态通知）相互独立
   - 直接就地修改父组件传入的 state（与 TaskMetaForm 一致）
   - 「发送测试消息」用样例结果真发一次，联调 webhook 与正文版式
   ============================================================ */
import { computed, onMounted, ref } from 'vue'
import { useI18n } from 'vue-i18n'
import Btn from '../Btn.vue'
import ToggleSwitch from '../notifications/ToggleSwitch.vue'
import { useToast } from '../Toast'
import { getWebhookRobots, testUiNotify } from '../../api/client'
import type { UiTaskType, WebhookRobot } from '../../api/types'
import type { NotifyState } from './types'

const props = defineProps<{
  state: NotifyState
  taskType: UiTaskType
  taskName: string
  taskId: string
}>()

const { t } = useI18n()
const toast = useToast()

const testing = ref(false)

/* ---------------- 机器人注册表（可选快捷填充，手动输入保留） ---------------- */

const robots = ref<WebhookRobot[]>([])

onMounted(() => {
  // 加载失败不影响主流程：下拉不出现，仍可手输地址
  void getWebhookRobots()
    .then((data) => { robots.value = data.robots })
    .catch(() => { robots.value = [] })
})

/** 当前 webhook 地址命中的机器人（控制下拉回显） */
const selectedRobotName = computed(
  () => robots.value.find((r) => r.url === props.state.notifyWebhook.trim())?.name ?? '',
)

function onPickRobot(name: string): void {
  const robot = robots.value.find((r) => r.name === name)
  if (robot) props.state.notifyWebhook = robot.url
}

async function sendTest(): Promise<void> {
  const webhook = props.state.notifyWebhook.trim()
  if (!webhook) {
    toast.error(t('uitasks.notifyWebhookRequired'))
    return
  }
  testing.value = true
  try {
    const result = await testUiNotify({
      task_type: props.taskType,
      task_name: props.taskName,
      task_id: props.taskId,
      webhook,
      format: props.state.notifyFormat,
      template: props.state.notifyTemplate,
      empty_policy: props.state.notifyEmptyPolicy,
      image_enabled: props.state.notifyImageEnabled,
    })
    if (result.ok) {
      toast.success(t('uitasks.notifyTestOk'))
    } else {
      toast.error(t('uitasks.notifyTestFail', { error: result.error ?? '' }))
    }
  } catch (error) {
    toast.error(
      t('uitasks.notifyTestFail', { error: (error as Error).message || '' }),
    )
  } finally {
    testing.value = false
  }
}
</script>

<template>
  <div class="notify">
    <div class="notify__head">
      <div class="notify__headText">
        <span class="notify__title">{{ t('uitasks.notifyTitle') }}</span>
        <span class="notify__desc">{{ t('uitasks.notifyHint') }}</span>
      </div>
      <ToggleSwitch v-model="props.state.notifyEnabled" />
    </div>

    <template v-if="props.state.notifyEnabled">
      <label class="notify__field">
        <span class="notify__label">
          {{ t('uitasks.notifyWebhook') }} <span class="notify__star">*</span>
        </span>
        <select
          v-if="robots.length"
          class="fd-input"
          :value="selectedRobotName"
          @change="onPickRobot(($event.target as HTMLSelectElement).value)"
        >
          <option value="">{{ t('uitasks.notifyPickRobot') }}</option>
          <option v-for="robot in robots" :key="robot.id" :value="robot.name">
            {{ robot.name }}
          </option>
        </select>
        <input
          v-model="props.state.notifyWebhook"
          class="fd-input fd-input--mono"
          type="text"
          :placeholder="t('uitasks.notifyWebhookPlaceholder')"
        />
      </label>

      <div class="notify__row">
        <label class="notify__field">
          <span class="notify__label">{{ t('uitasks.notifyFormat') }}</span>
          <select v-model="props.state.notifyFormat" class="fd-input">
            <option value="auto">{{ t('uitasks.notifyFormatAuto') }}</option>
            <option value="markdown">{{ t('uitasks.notifyFormatMarkdown') }}</option>
            <option value="text">{{ t('uitasks.notifyFormatText') }}</option>
          </select>
        </label>
        <label class="notify__field">
          <span class="notify__label">{{ t('uitasks.notifyEmpty') }}</span>
          <select v-model="props.state.notifyEmptyPolicy" class="fd-input">
            <option value="ignore">{{ t('uitasks.notifyEmptyIgnore') }}</option>
            <option value="warn">{{ t('uitasks.notifyEmptyWarn') }}</option>
          </select>
        </label>
      </div>

      <div class="notify__imageRow">
        <div class="notify__headText">
          <span class="notify__label">{{ t('uitasks.notifyImageTitle') }}</span>
          <span class="notify__hint">{{ t('uitasks.notifyImageHint') }}</span>
        </div>
        <ToggleSwitch v-model="props.state.notifyImageEnabled" />
      </div>

      <label class="notify__field">
        <span class="notify__label">{{ t('uitasks.notifyTemplate') }}</span>
        <textarea
          v-model="props.state.notifyTemplate"
          class="fd-input notify__textarea"
          rows="5"
          :placeholder="t('uitasks.notifyTemplatePlaceholder')"
        />
        <span class="notify__hint">{{ t('uitasks.notifyTemplateHint') }}</span>
      </label>

      <div class="notify__actions">
        <Btn size="sm" :loading="testing" @click="sendTest">
          {{ t('uitasks.notifyTestBtn') }}
        </Btn>
        <Btn
          v-if="props.state.notifyTemplate.trim()"
          size="sm"
          @click="props.state.notifyTemplate = ''"
        >
          {{ t('uitasks.notifyResetTemplate') }}
        </Btn>
      </div>
    </template>
  </div>
</template>

<style scoped>
.notify {
  display: flex;
  flex-direction: column;
  gap: 12px;
  padding: 14px;
  border: 1px solid var(--border);
  border-radius: var(--radius-md);
  background: var(--surface-2);
}

.notify__head {
  display: flex;
  align-items: flex-start;
  justify-content: space-between;
  gap: 12px;
}

.notify__headText {
  display: flex;
  flex-direction: column;
  gap: 4px;
}

.notify__title {
  font-size: 13px;
  font-weight: 600;
  color: var(--text);
}

.notify__desc,
.notify__hint {
  font-size: 12px;
  line-height: 1.5;
  color: var(--text-faint);
}

.notify__row {
  display: grid;
  grid-template-columns: 1fr 1fr;
  gap: 12px;
}

.notify__imageRow {
  display: flex;
  align-items: flex-start;
  justify-content: space-between;
  gap: 12px;
  padding: 10px 12px;
  border: 1px solid var(--border);
  border-radius: var(--radius-md);
  background: var(--surface);
}

.notify__field {
  display: flex;
  flex-direction: column;
  gap: 6px;
}

.notify__label {
  font-size: 12px;
  color: var(--text-faint);
}

.notify__star {
  color: var(--danger, #e5484d);
}

.notify__textarea {
  resize: vertical;
  min-height: 96px;
  font-family: var(--font-mono);
  line-height: 1.5;
}

.notify__actions {
  display: flex;
  gap: 8px;
}
</style>
