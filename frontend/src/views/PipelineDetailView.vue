<script setup lang="ts">
/* ============================================================
   PipelineDetailView：流水线详情
   - 头部：name/id/description + paused 徽标 + 操作组（立即运行[参数弹窗]/
     暂停/恢复）+ 查看统计链接
   - 任务列表 / 触发器区（未来执行计划 + 禁用启用）
   - 运行历史（分页 + 筛选 + 30s 自刷新，见 RunHistoryTable）
   ============================================================ */
import { computed, onMounted, ref, watch } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import { useI18n } from 'vue-i18n'
import { getPipeline, runPipeline, pausePipeline, resumePipeline, getUiPipelines } from '../api/client'
import type { PipelineDetail } from '../api/types'
import { useAppStore } from '../stores/app'
import { useToast } from '../components/Toast'
import PageHeader from '../components/PageHeader.vue'
import Card from '../components/Card.vue'
import Empty from '../components/Empty.vue'
import Modal from '../components/Modal.vue'
import Btn from '../components/Btn.vue'
import Spinner from '../components/Spinner.vue'
import TaskList from '../components/pipeline/TaskList.vue'
import TriggerList from '../components/pipeline/TriggerList.vue'
import RunHistoryTable from '../components/pipeline/RunHistoryTable.vue'
import ParamsForm from '../components/pipeline/ParamsForm.vue'
import BackfillModal from '../components/BackfillModal.vue'

const route = useRoute()
const router = useRouter()
const appStore = useAppStore()
const toast = useToast()
const { t } = useI18n()

const pipelineId = computed(() => String(route.params.id ?? ''))

/* ---------------- 加载 ---------------- */

const detail = ref<PipelineDetail | null>(null)
const loading = ref(true)
const loadError = ref<string | null>(null)
/* 是否为 UI 配置的 SQL/存储过程任务：是则提供「补数」入口 */
const isUiTask = ref(false)
const backfillOpen = ref(false)

async function load(): Promise<void> {
  loading.value = true
  loadError.value = null
  appStore.begin()
  try {
    const [detailData, uiList] = await Promise.all([
      getPipeline(pipelineId.value),
      getUiPipelines().catch(() => ({ items: [] })),
    ])
    detail.value = detailData
    isUiTask.value = uiList.items.some((row) => row.id === detailData.id)
  } catch (error) {
    detail.value = null
    isUiTask.value = false
    loadError.value = (error as Error).message || t('detail.loadFailed')
  } finally {
    loading.value = false
    appStore.end()
  }
}

onMounted(load)

watch(pipelineId, () => {
  closeRunModal()
  void load()
})

/* ---------------- 立即运行 ---------------- */

const runModalOpen = ref(false)
const runSubmitting = ref(false)
const paramsFormRef = ref<InstanceType<typeof ParamsForm> | null>(null)

function closeRunModal(): void {
  runModalOpen.value = false
}

async function startRun(): Promise<void> {
  const current = detail.value
  if (!current) return
  if (!current.has_params) {
    // 无参数直接跑
    runSubmitting.value = true
    try {
      const result = await runPipeline(current.id, null)
      toast.success(t('pipelines.runTriggered', { name: current.name, id: result.run_id }))
      void router.push(`/runs/${result.run_id}`)
    } catch (error) {
      toast.error((error as Error).message || t('pipelines.runTriggerFailed'))
    } finally {
      runSubmitting.value = false
    }
    return
  }
  runModalOpen.value = true
}

async function submitRunWithParams(): Promise<void> {
  const current = detail.value
  if (!current) return
  const form = paramsFormRef.value
  if (!form) return
  const problem = form.validate()
  if (problem) {
    toast.error(problem)
    return
  }
  const params = form.getValues()
  runSubmitting.value = true
  try {
    const result = await runPipeline(current.id, params)
    toast.success(t('pipelines.runTriggered', { name: current.name, id: result.run_id }))
    runModalOpen.value = false
    void router.push(`/runs/${result.run_id}`)
  } catch (error) {
    // 后端 422 参数校验错误：detail 已被 client 提取为可读文本
    toast.error((error as Error).message || t('detail.paramsInvalid'))
  } finally {
    runSubmitting.value = false
  }
}

/* ---------------- 暂停 / 恢复 ---------------- */

const pauseBusy = ref(false)

async function togglePause(): Promise<void> {
  const current = detail.value
  if (!current) return
  pauseBusy.value = true
  try {
    if (current.paused) {
      await resumePipeline(current.id)
      toast.success(t('pipelines.resumed', { name: current.name }))
    } else {
      await pausePipeline(current.id)
      toast.warning(t('pipelines.pausedForever', { name: current.name }))
    }
    await load()
  } catch (error) {
    toast.error((error as Error).message || t('common.operationFailed'))
  } finally {
    pauseBusy.value = false
  }
}
</script>

<template>
  <div>
    <!-- 返回链接 -->
    <RouterLink class="back" :to="{ name: 'pipelines' }">
      <svg viewBox="0 0 16 16" fill="none" aria-hidden="true">
        <path d="M10 3 L5 8 L10 13" stroke="currentColor" stroke-width="1.6" stroke-linecap="round" stroke-linejoin="round" />
      </svg>
      {{ t('detail.backToList') }}
    </RouterLink>

    <PageHeader
      :title="detail?.name ?? (loading ? t('common.loading') : pipelineId)"
      :subtitle="detail?.description ?? t('detail.defaultSubtitle')"
    >
      <template #actions>
        <code v-if="detail" class="pid-chip">{{ detail.id }}</code>
        <span v-if="detail?.paused" class="fd-tag fd-tag--warning badge-paused">{{ t('common.paused') }}</span>
        <RouterLink
          v-if="detail"
          class="stats-link"
          :to="`/pipelines/${detail.id}/stats`"
          :title="t('detail.statsLinkTitle')"
        >
          <svg viewBox="0 0 16 16" fill="none" aria-hidden="true">
            <path d="M2.5 13.5 V8.5 M6.17 13.5 V4.5 M9.83 13.5 V7 M13.5 13.5 V2.5" stroke="currentColor" stroke-width="1.6" stroke-linecap="round" />
          </svg>
          {{ t('detail.statsLink') }}
        </RouterLink>
        <Btn
          v-if="detail"
          size="sm"
          variant="primary"
          :loading="runSubmitting && !detail.has_params"
          @click="startRun"
        >
          {{ detail.has_params ? t('detail.runWithParams') : t('common.runNow') }}
        </Btn>
        <Btn v-if="detail && isUiTask" size="sm" @click="backfillOpen = true">
          {{ t('uitasks.backfillBtn') }}
        </Btn>
        <Btn v-if="detail" size="sm" :loading="pauseBusy" @click="togglePause">
          {{ detail.paused ? t('detail.resumeScheduling') : t('detail.pauseScheduling') }}
        </Btn>
      </template>
    </PageHeader>

    <!-- 补数 / 回填（仅 UI 任务） -->
    <BackfillModal
      v-if="detail"
      :open="backfillOpen"
      :pipeline-id="detail.id"
      :pipeline-name="detail.name"
      @close="backfillOpen = false"
    />

    <!-- 加载 / 错误 / 未找到 -->
    <div v-if="loading" class="page-loading"><Spinner :size="16" /> {{ t('detail.loadingDetail') }}</div>
    <Card v-else-if="loadError || !detail" :padded="false">
      <Empty
        :title="t('detail.loadFailedTitle')"
        :description="loadError ?? t('detail.notFound')"
      >
        <Btn size="sm" @click="load">{{ t('common.retry') }}</Btn>
      </Empty>
    </Card>

    <template v-else>
      <!-- 任务 + 触发器 双栏 -->
      <section class="grid-2">
        <Card :title="t('detail.tasksTitle')" :subtitle="t('detail.tasksSubtitle', { n: detail.tasks.length })" :padded="false">
          <TaskList v-if="detail.tasks.length" :tasks="detail.tasks" />
          <Empty v-else :title="t('detail.noTasksTitle')" :description="t('detail.noTasksDesc')" />
        </Card>

        <Card :title="t('detail.triggersTitle')" :subtitle="t('detail.triggersSubtitle')" :padded="false">
          <TriggerList :pipeline-id="detail.id" :triggers="detail.triggers" @refresh="load" />
        </Card>
      </section>

      <!-- 运行历史 -->
      <Card
        :title="t('detail.historyTitle')"
        :subtitle="t('detail.historySubtitle')"
        :padded="false"
        class="history-card"
      >
        <RunHistoryTable :pipeline-id="detail.id" :page-size="15" />
      </Card>
    </template>

    <!-- 参数运行弹窗（仅 has_params） -->
    <Modal
      :open="runModalOpen"
      :title="t('detail.runModalTitle', { name: detail?.name ?? '' })"
      width="520px"
      @close="closeRunModal"
    >
      <p v-if="detail?.params_schema" class="modal-hint">
        {{ t('detail.runModalHint') }}
      </p>
      <ParamsForm
        v-if="detail?.params_schema"
        ref="paramsFormRef"
        :schema="detail.params_schema"
      />
      <p v-else class="modal-hint">{{ t('detail.noParamsHint') }}</p>
      <template #footer>
        <Btn size="sm" @click="closeRunModal">{{ t('common.cancel') }}</Btn>
        <Btn size="sm" variant="primary" :loading="runSubmitting" @click="submitRunWithParams">
          {{ t('detail.runButton') }}
        </Btn>
      </template>
    </Modal>
  </div>
</template>

<style scoped>
.back {
  display: inline-flex;
  align-items: center;
  gap: 6px;
  margin-bottom: 12px;
  font-size: 12.5px;
  color: var(--text-muted);
  transition: color var(--transition-fast);
}

.back:hover {
  color: var(--accent);
}

.back svg {
  width: 13px;
  height: 13px;
}

.pid-chip {
  font-size: 12px;
  color: var(--info);
  background: var(--info-soft);
  border: 1px solid rgba(56, 209, 230, 0.25);
  border-radius: var(--radius-pill);
  padding: 3px 10px;
}

/* 尺寸微调：底子在 .fd-tag--warning（styles/shared.css） */
.badge-paused {
  padding: 3px 10px;
  font-size: 12px;
}

.stats-link {
  display: inline-flex;
  align-items: center;
  gap: 6px;
  padding: 4px 11px;
  border: 1px solid var(--border-strong);
  border-radius: var(--radius-sm);
  font-family: var(--font-display);
  font-size: 12px;
  letter-spacing: 0.02em;
  color: var(--text);
  transition: var(--transition-fast);
}

.stats-link:hover {
  color: var(--accent);
  border-color: var(--accent-line);
  background: var(--accent-soft);
  box-shadow: var(--shadow-glow);
}

.stats-link svg {
  width: 13px;
  height: 13px;
}

/* page-loading / grid-2 在 styles/shared.css */

.history-card {
  margin-bottom: 0;
}

.modal-hint {
  margin-bottom: 16px;
  font-size: 13px;
  color: var(--text-muted);
}
</style>
