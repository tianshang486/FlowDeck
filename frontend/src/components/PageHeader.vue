<script setup lang="ts">
withDefaults(
  defineProps<{
    title: string
    subtitle?: string
  }>(),
  {
    title: '',
    subtitle: undefined,
  },
)
</script>

<template>
  <div class="page-header">
    <div class="page-header__main">
      <h2 class="page-header__title">{{ title }}</h2>
      <p v-if="subtitle" class="page-header__subtitle">{{ subtitle }}</p>
    </div>
    <div v-if="$slots.actions" class="page-header__actions">
      <slot name="actions" />
    </div>
  </div>
</template>

<style scoped>
.page-header {
  display: flex;
  align-items: flex-end;
  justify-content: space-between;
  gap: 16px;
  margin-bottom: 22px;
}

.page-header__main {
  position: relative;
  padding-left: 14px;
  min-width: 0;
}

/* 琥珀刻度条：精密仪表的读数起点 */
.page-header__main::before {
  content: '';
  position: absolute;
  left: 0;
  top: 6px;
  bottom: 6px;
  width: 3px;
  border-radius: 2px;
  background: linear-gradient(180deg, var(--accent), var(--accent-line));
}

.page-header__title {
  font-size: 21px;
  letter-spacing: 0.02em;
}

.page-header__subtitle {
  margin-top: 3px;
  font-size: 13px;
  color: var(--text-muted);
}

.page-header__actions {
  display: flex;
  align-items: center;
  gap: 10px;
  flex: none;
}
</style>
