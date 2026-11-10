<script setup lang="ts">
/**
 * 企微机器人注册表卡片（设置页）：卡片只显示名称 chips，
 * 增删改查 / YAML 导入都在弹窗内。样式尽量复用全局 fd-* 与组件库。
 */
import { onMounted, reactive, ref } from 'vue'
import { useI18n } from 'vue-i18n'
import Card from './Card.vue'
import Modal from './Modal.vue'
import Btn from './Btn.vue'
import { useToast } from './Toast'
import {
  createWebhookRobot,
  deleteWebhookRobot,
  getWebhookRobots,
  importWebhookRobots,
  updateWebhookRobot,
} from '../api/client'
import type { WebhookImportResult, WebhookRobot, WebhookRobotInput } from '../api/types'

const { t } = useI18n()
const toast = useToast()

const robots = ref<WebhookRobot[]>([])
const robotsLoading = ref(true)

async function loadRobots(): Promise<void> {
  robotsLoading.value = true
  try {
    robots.value = (await getWebhookRobots()).robots
  } catch (error) {
    toast.error((error as Error).message || t('settings.robotsLoadFailed'))
  } finally {
    robotsLoading.value = false
  }
}

onMounted(() => {
  void loadRobots()
})

/** 新建 / 编辑 */
const robotFormOpen = ref(false)
const robotEditing = ref<WebhookRobot | null>(null)
const robotSaving = ref(false)
const robotForm = reactive({ name: '', url: '', note: '' })

function openRobotCreate(): void {
  robotEditing.value = null
  robotForm.name = ''
  robotForm.url = ''
  robotForm.note = ''
  robotFormOpen.value = true
}

function openRobotEdit(robot: WebhookRobot): void {
  robotEditing.value = robot
  robotForm.name = robot.name
  robotForm.url = robot.url
  robotForm.note = robot.note
  robotFormOpen.value = true
}

async function saveRobot(): Promise<void> {
  if (!robotForm.name.trim()) {
    toast.error(t('settings.robotsNameRequired'))
    return
  }
  if (!/^https?:\/\//i.test(robotForm.url.trim())) {
    toast.error(t('settings.robotsUrlInvalid'))
    return
  }
  robotSaving.value = true
  try {
    const input: WebhookRobotInput = {
      name: robotForm.name.trim(),
      url: robotForm.url.trim(),
      note: robotForm.note.trim(),
    }
    if (robotEditing.value) {
      await updateWebhookRobot(robotEditing.value.id, input)
      toast.success(t('settings.robotsSaved', { name: input.name }))
    } else {
      await createWebhookRobot(input)
      toast.success(t('settings.robotsCreated', { name: input.name }))
    }
    robotFormOpen.value = false
    await loadRobots()
  } catch (error) {
    toast.error((error as Error).message || t('common.operationFailed'))
  } finally {
    robotSaving.value = false
  }
}

/** 管理弹窗：打开时顺带刷新 */
const robotManageOpen = ref(false)

function openRobotManage(): void {
  robotManageOpen.value = true
  void loadRobots()
}

/** 删除 */
const robotDeleteTarget = ref<WebhookRobot | null>(null)
const robotDeleting = ref(false)

async function confirmDeleteRobot(): Promise<void> {
  const target = robotDeleteTarget.value
  if (!target) return
  robotDeleting.value = true
  try {
    await deleteWebhookRobot(target.id)
    toast.success(t('settings.robotsDeleted', { name: target.name }))
    robotDeleteTarget.value = null
    await loadRobots()
  } catch (error) {
    toast.error((error as Error).message || t('common.operationFailed'))
  } finally {
    robotDeleting.value = false
  }
}

/** webhooks.yaml 导入 */
const robotImportOpen = ref(false)
const robotImportText = ref('')
const robotImporting = ref(false)
const robotImportResult = ref<WebhookImportResult | null>(null)

function openRobotImport(): void {
  robotImportResult.value = null
  robotImportOpen.value = true
}

async function runRobotImport(): Promise<void> {
  if (!robotImportText.value.trim()) {
    toast.error(t('settings.robotsImportEmpty'))
    return
  }
  robotImporting.value = true
  try {
    robotImportResult.value = await importWebhookRobots(robotImportText.value)
    await loadRobots()
  } catch (error) {
    toast.error((error as Error).message || t('common.operationFailed'))
  } finally {
    robotImporting.value = false
  }
}
</script>

<template>
  <Card :title="t('settings.robotsTitle')" :subtitle="t('settings.robotsDesc')" padded>
    <template #actions>
      <Btn size="sm" @click="openRobotImport">{{ t('settings.robotsImportBtn') }}</Btn>
      <Btn size="sm" variant="primary" @click="openRobotManage">{{ t('settings.robotsManageBtn') }}</Btn>
    </template>

    <div class="rb-summary">
      <template v-if="robots.length">
        <span
          v-for="robot in robots"
          :key="robot.id"
          class="fd-tag fd-tag--neutral"
          :title="robot.note || robot.url"
        >
          {{ robot.name }}
        </span>
      </template>
      <p v-else class="fd-hint">{{ t('settings.robotsEmpty') }}</p>
    </div>
    <p class="fd-hint">{{ t('settings.robotsHint') }}</p>
  </Card>

  <!-- 管理（滚动表格） -->
  <Modal
    :open="robotManageOpen"
    :title="t('settings.robotsManageTitle')"
    width="720px"
    @close="robotManageOpen = false"
  >
    <div class="rb-stack">
      <Btn size="sm" variant="primary" @click="openRobotCreate">{{ t('settings.robotsCreateBtn') }}</Btn>

      <p v-if="robotsLoading" class="fd-hint">{{ t('common.loading') }}</p>
      <div v-else class="rb-scroll">
        <table class="rb-table">
          <thead>
            <tr>
              <th>{{ t('settings.robotsColName') }}</th>
              <th>{{ t('settings.robotsColUrl') }}</th>
              <th>{{ t('settings.robotsColNote') }}</th>
              <th></th>
            </tr>
          </thead>
          <tbody>
            <tr v-for="robot in robots" :key="robot.id">
              <td :title="robot.name">{{ robot.name }}</td>
              <td><code class="rb-url" :title="robot.url">{{ robot.url }}</code></td>
              <td><span class="rb-clip" :title="robot.note">{{ robot.note || '—' }}</span></td>
              <td>
                <span class="rb-actions">
                  <Btn size="sm" @click="openRobotEdit(robot)">{{ t('common.edit') }}</Btn>
                  <Btn size="sm" variant="danger" @click="robotDeleteTarget = robot">{{ t('common.delete') }}</Btn>
                </span>
              </td>
            </tr>
          </tbody>
        </table>
      </div>
    </div>
    <template #footer>
      <Btn size="sm" @click="robotManageOpen = false">{{ t('common.close') }}</Btn>
    </template>
  </Modal>

  <!-- 新建 / 编辑 -->
  <Modal
    :open="robotFormOpen"
    :title="robotEditing ? t('settings.robotsEditTitle') : t('settings.robotsCreateTitle')"
    width="520px"
    @close="robotFormOpen = false"
  >
    <div class="rb-stack">
      <input
        v-model="robotForm.name"
        class="fd-input fd-input--surface"
        type="text"
        :placeholder="t('settings.robotsNamePlaceholder')"
      />
      <input
        v-model="robotForm.url"
        class="fd-input fd-input--surface fd-input--mono"
        type="text"
        placeholder="https://qyapi.weixin.qq.com/cgi-bin/webhook/send?key=…"
      />
      <input
        v-model="robotForm.note"
        class="fd-input fd-input--surface"
        type="text"
        :placeholder="t('settings.robotsNotePlaceholder')"
      />
    </div>
    <template #footer>
      <Btn size="sm" @click="robotFormOpen = false">{{ t('common.cancel') }}</Btn>
      <Btn size="sm" variant="primary" :loading="robotSaving" @click="saveRobot">{{ t('common.save') }}</Btn>
    </template>
  </Modal>

  <!-- YAML 导入 -->
  <Modal
    :open="robotImportOpen"
    :title="t('settings.robotsImportTitle')"
    width="560px"
    @close="robotImportOpen = false"
  >
    <div class="rb-stack">
      <p class="fd-hint">{{ t('settings.robotsImportHint') }}</p>
      <textarea
        v-model="robotImportText"
        class="fd-input fd-input--surface fd-input--mono"
        rows="8"
        spellcheck="false"
      />
      <p v-if="robotImportResult" class="fd-hint">
        {{ t('settings.robotsImportCreated', { count: robotImportResult.created_count }) }}，
        {{ t('settings.robotsImportUpdated', { count: robotImportResult.updated_count }) }}
        <template v-if="robotImportResult.skipped.length">
          ，{{ t('settings.robotsImportSkipped', { names: robotImportResult.skipped.join('、') }) }}
        </template>
      </p>
    </div>
    <template #footer>
      <Btn size="sm" @click="robotImportOpen = false">{{ t('common.close') }}</Btn>
      <Btn size="sm" variant="primary" :loading="robotImporting" @click="runRobotImport">
        {{ t('settings.robotsImportBtn') }}
      </Btn>
    </template>
  </Modal>

  <!-- 删除确认 -->
  <Modal
    :open="robotDeleteTarget !== null"
    :title="t('settings.robotsDeleteTitle')"
    width="440px"
    @close="robotDeleteTarget = null"
  >
    <p class="fd-hint">
      {{ t('settings.robotsDeleteConfirm') }}<strong>{{ robotDeleteTarget?.name }}</strong>？
    </p>
    <template #footer>
      <Btn size="sm" @click="robotDeleteTarget = null">{{ t('common.cancel') }}</Btn>
      <Btn size="sm" variant="danger" :loading="robotDeleting" @click="confirmDeleteRobot">
        {{ t('common.delete') }}
      </Btn>
    </template>
  </Modal>
</template>

<style scoped>
.rb-summary {
  display: flex;
  flex-wrap: wrap;
  gap: 8px;
  align-items: center;
  min-height: 26px;
}

.rb-stack {
  display: flex;
  flex-direction: column;
  gap: 12px;
}

.rb-scroll {
  overflow: auto;
  max-height: 320px;
  border: 1px solid var(--border);
  border-radius: var(--radius-md);
}

.rb-table {
  width: 100%;
  border-collapse: collapse;
  font-size: 12.5px;
  table-layout: fixed;
}

/* 固定列宽：名称/备注/操作固定，URL 列吃剩余宽度并省略号截断 */
.rb-table th:first-child,
.rb-table td:first-child {
  width: 96px;
}

.rb-table th:nth-child(3),
.rb-table td:nth-child(3) {
  width: 120px;
}

.rb-table th:last-child,
.rb-table td:last-child {
  width: 108px;
}

.rb-table td:last-child {
  white-space: nowrap;
}

.rb-table th {
  position: sticky;
  top: 0;
  background: var(--surface-2);
  padding: 6px 10px;
  text-align: left;
  font-weight: 500;
  color: var(--text-faint);
  border-bottom: 1px solid var(--border);
  white-space: nowrap;
}

.rb-table td {
  padding: 8px 10px;
  border-bottom: 1px solid var(--border);
}

.rb-url,
.rb-clip {
  display: block;
  max-width: 100%;
  overflow: hidden;
  white-space: nowrap;
  text-overflow: ellipsis;
}

.rb-url {
  font-family: var(--font-mono);
  font-size: 11.5px;
  color: var(--text-muted);
}

.rb-actions {
  display: inline-flex;
  gap: 6px;
}
</style>
