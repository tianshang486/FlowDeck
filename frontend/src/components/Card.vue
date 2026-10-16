<script setup lang="ts">
withDefaults(
  defineProps<{
    title?: string
    subtitle?: string
    /** 是否保留内边距（嵌套表格/列表时可关闭） */
    padded?: boolean
    /** 悬停浮起（可点击卡片） */
    hoverable?: boolean
  }>(),
  {
    title: undefined,
    subtitle: undefined,
    padded: true,
    hoverable: false,
  },
)
</script>

<template>
  <section class="card" :class="{ 'card--hoverable': hoverable, 'card--flush': !padded }">
    <header v-if="title || $slots.actions" class="card__header">
      <div class="card__heading">
        <h3 class="card__title">{{ title }}</h3>
        <p v-if="subtitle" class="card__subtitle">{{ subtitle }}</p>
      </div>
      <div v-if="$slots.actions" class="card__actions">
        <slot name="actions" />
      </div>
    </header>
    <div class="card__body">
      <slot />
    </div>
  </section>
</template>

<style scoped>
.card {
  position: relative;
  background: var(--surface);
  border: 1px solid var(--card-border);
  border-radius: var(--radius-lg);
  box-shadow: var(--shadow-1), var(--card-inset);
  transition:
    border-color var(--transition-fast),
    box-shadow var(--transition-base),
    transform var(--transition-base);
}

/* 暗色下的微内发光边框（accent 4~5% 透明度勾边） */
.card::before {
  content: '';
  position: absolute;
  inset: 0;
  border-radius: inherit;
  padding: 1px;
  background: linear-gradient(160deg, var(--card-rim), transparent 45%);
  -webkit-mask: linear-gradient(#000 0 0) content-box, linear-gradient(#000 0 0);
  -webkit-mask-composite: xor;
  mask: linear-gradient(#000 0 0) content-box, linear-gradient(#000 0 0);
  mask-composite: exclude;
  pointer-events: none;
}

.card--hoverable:hover {
  transform: translateY(-2px);
  border-color: var(--accent-line);
  box-shadow: var(--shadow-2), var(--card-inset), var(--shadow-glow);
}

.card__header {
  display: flex;
  align-items: flex-start;
  justify-content: space-between;
  gap: 16px;
  padding: 16px 20px 0;
}

.card__title {
  font-size: 15px;
  letter-spacing: 0.02em;
}

.card__subtitle {
  margin-top: 2px;
  font-size: 12px;
  color: var(--text-muted);
}

.card__actions {
  display: flex;
  align-items: center;
  gap: 8px;
  flex: none;
}

.card__body {
  padding: 16px 20px 20px;
}

.card--flush .card__body {
  padding: 0;
}
</style>
