<script setup lang="ts">
/* 任务链路列表：顺序编号 + 任务名 + id/description（流水线详情页用） */
import type { PipelineTask } from '../../api/types'

withDefaults(
  defineProps<{
    tasks: PipelineTask[]
  }>(),
  {
    tasks: () => [],
  },
)
</script>

<template>
  <ol class="tasks">
    <li v-for="(task, index) in tasks" :key="task.id" class="task">
      <span class="task__index">{{ String(index + 1).padStart(2, '0') }}</span>
      <div class="task__body">
        <div class="task__name-row">
          <span class="task__name">{{ task.name }}</span>
          <code class="task__id">{{ task.id }}</code>
        </div>
        <p v-if="task.description" class="task__desc" :title="task.description">
          {{ task.description }}
        </p>
      </div>
      <!-- 链路连接箭头（非末位） -->
      <svg
        v-if="index < tasks.length - 1"
        class="task__link"
        viewBox="0 0 24 14"
        fill="none"
        aria-hidden="true"
      >
        <path d="M12 2 V9 M8 7 L12 11 L16 7" stroke="currentColor" stroke-width="1.5" stroke-linecap="round" stroke-linejoin="round" />
      </svg>
    </li>
  </ol>
</template>

<style scoped>
.tasks {
  display: flex;
  flex-direction: column;
}

.task {
  position: relative;
  display: flex;
  align-items: flex-start;
  gap: 14px;
  padding: 12px 20px;
  border-bottom: 1px solid var(--border);
}

.task:last-child {
  border-bottom: none;
}

.task__index {
  flex: none;
  margin-top: 1px;
  font-family: var(--font-mono);
  font-size: 12px;
  font-weight: 700;
  color: var(--accent);
  background: var(--accent-soft);
  border: 1px solid var(--accent-line);
  border-radius: var(--radius-xs);
  padding: 1px 7px;
  letter-spacing: 0.05em;
}

.task__body {
  flex: 1;
  min-width: 0;
  display: flex;
  flex-direction: column;
  gap: 2px;
}

.task__name-row {
  display: flex;
  align-items: baseline;
  gap: 10px;
  flex-wrap: wrap;
}

.task__name {
  font-family: var(--font-display);
  font-size: 14px;
  font-weight: 600;
  color: var(--text-strong);
  letter-spacing: 0.02em;
}

.task__id {
  font-size: 11.5px;
  color: var(--text-faint);
}

.task__desc {
  font-size: 12.5px;
  color: var(--text-muted);
  white-space: nowrap;
  overflow: hidden;
  text-overflow: ellipsis;
}

/* 下一任务箭头 */
.task__link {
  position: absolute;
  left: 26px;
  bottom: -13px;
  width: 22px;
  height: 13px;
  color: var(--text-faint);
  z-index: 1;
  background: var(--surface);
}
</style>
