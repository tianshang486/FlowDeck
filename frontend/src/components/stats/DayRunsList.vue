<script setup lang="ts">
/* ============================================================
   DayRunsList：某日运行明细（热力图点击后展开）
   列：Run ID（等宽）/ 状态 / 开始时间 / 耗时；行点击 → 运行详情
   ============================================================ */
import { computed } from 'vue'
import { useI18n } from 'vue-i18n'
import { useRouter } from 'vue-router'
import type { PipelineRunStat } from '../../api/types'
import { formatDateTime, formatDuration } from '../../composables/format'
import StatusBadge from '../StatusBadge.vue'
import Empty from '../Empty.vue'

const { t } = useI18n()
const router = useRouter()

const props = defineProps<{
  date: string
  runs: PipelineRunStat[]
}>()

const sorted = computed(() =>
  props.runs.slice().sort((a, b) => a.start_time.localeCompare(b.start_time)),
)

function openRun(run: PipelineRunStat): void {
  void router.push(`/runs/${run.id}`)
}
</script>

<template>
  <div class="drl">
    <div class="drl__head">
      <span class="drl__date">{{ props.date }}</span>
      <i18n-t keypath="stats.dayRunsCount" tag="span" class="drl__count" scope="global">
        <template #n><strong>{{ sorted.length }}</strong></template>
      </i18n-t>
    </div>

    <Empty
      v-if="!sorted.length"
      :title="t('stats.dayRunsEmptyTitle')"
      :description="t('stats.dayRunsEmptyDesc')"
    />
    <table v-else class="drl__table">
      <thead>
        <tr>
          <th class="drl__col-id">Run</th>
          <th class="drl__col-status">{{ t('stats.colStatus') }}</th>
          <th>{{ t('common.startTime') }}</th>
          <th class="drl__col-duration">{{ t('common.duration') }}</th>
        </tr>
      </thead>
      <tbody>
        <tr v-for="run in sorted" :key="run.id" class="drl__row" @click="openRun(run)">
          <td><span class="drl__mono">#{{ run.id }}</span></td>
          <td><StatusBadge :status="run.status" /></td>
          <td>
            <span class="drl__mono" :title="formatDateTime(run.start_time)">
              {{ formatDateTime(run.start_time) }}
            </span>
          </td>
          <td><span class="drl__mono drl__mono--dim">{{ formatDuration(run.duration) }}</span></td>
        </tr>
      </tbody>
    </table>
  </div>
</template>

<style scoped>
.drl {
  margin-top: 16px;
  border-top: 1px dashed var(--border-strong);
  padding-top: 14px;
}

.drl__head {
  display: flex;
  align-items: baseline;
  gap: 12px;
  margin-bottom: 8px;
}

.drl__date {
  font-family: var(--font-mono);
  font-size: 13px;
  font-weight: 600;
  color: var(--accent);
}

.drl__count {
  font-size: 12px;
  color: var(--text-muted);
}

.drl__count strong {
  font-family: var(--font-mono);
  color: var(--text);
}

.drl__table {
  width: 100%;
  table-layout: fixed;
  font-size: 13px;
}

/* 固定布局下单元格超长省略号截断，不横向滚动 */
.drl__table th,
.drl__table td {
  overflow: hidden;
  white-space: nowrap;
  text-overflow: ellipsis;
}

.drl__row {
  cursor: pointer;
}

.drl__mono {
  font-family: var(--font-mono);
  font-size: 12.5px;
  font-variant-numeric: tabular-nums;
}

.drl__mono--dim {
  color: var(--text-muted);
}

.drl__col-id {
  width: 90px;
}

.drl__col-status {
  width: 96px;
}

.drl__col-duration {
  width: 110px;
}
</style>
