<script setup lang="ts">
withDefaults(
  defineProps<{
    title: string
    description?: string
  }>(),
  {
    title: '',
    description: undefined,
  },
)
</script>

<template>
  <div class="empty">
    <!-- 插画：流入虚线尽头的节点（调度空转意象） -->
    <svg class="empty__art" viewBox="0 0 160 96" fill="none" aria-hidden="true">
      <rect x="14" y="30" width="26" height="36" rx="7" class="empty__node empty__node--on" />
      <path
        d="M42 48 C 66 48 66 26 92 26"
        class="empty__flow empty__flow--amber"
        stroke-dasharray="5 7"
      />
      <path
        d="M42 48 C 68 48 68 70 94 70"
        class="empty__flow empty__flow--cyan"
        stroke-dasharray="5 7"
      />
      <circle cx="108" cy="26" r="9" class="empty__node" />
      <rect x="122" y="56" width="22" height="28" rx="6" class="empty__node" />
      <path d="M148 34 l0 0" class="empty__flow" />
      <circle cx="134" cy="18" r="2.5" class="empty__spark empty__spark--a" />
      <circle cx="98" cy="80" r="2" class="empty__spark empty__spark--b" />
      <circle cx="40" cy="14" r="2" class="empty__spark empty__spark--c" />
    </svg>
    <p class="empty__title">{{ title }}</p>
    <p v-if="description" class="empty__desc">{{ description }}</p>
    <div v-if="$slots.default" class="empty__actions">
      <slot />
    </div>
  </div>
</template>

<style scoped>
.empty {
  display: flex;
  flex-direction: column;
  align-items: center;
  text-align: center;
  padding: 44px 24px 40px;
}

.empty__art {
  width: 160px;
  height: 96px;
  margin-bottom: 18px;
}

.empty__node {
  fill: none;
  stroke: var(--text-faint);
  stroke-width: 1.6;
}

.empty__node--on {
  stroke: var(--accent);
  fill: var(--accent-soft);
}

.empty__flow {
  stroke: var(--text-faint);
  stroke-width: 1.6;
  stroke-linecap: round;
  opacity: 0.8;
}

.empty__flow--amber {
  stroke: var(--accent);
  animation: empty-dash 3.2s linear infinite;
}

.empty__flow--cyan {
  stroke: var(--info);
  animation: empty-dash 3.2s linear infinite;
  animation-delay: -1.4s;
}

.empty__spark {
  fill: var(--accent);
  opacity: 0.6;
}

.empty__spark--a {
  animation: empty-blink 2.4s ease-in-out infinite;
}

.empty__spark--b {
  animation: empty-blink 2.4s ease-in-out infinite;
  animation-delay: -0.8s;
  fill: var(--info);
}

.empty__spark--c {
  animation: empty-blink 2.4s ease-in-out infinite;
  animation-delay: -1.6s;
}

.empty__title {
  font-family: var(--font-display);
  font-size: 15px;
  font-weight: 600;
  color: var(--text);
}

.empty__desc {
  margin-top: 6px;
  max-width: 380px;
  font-size: 13px;
  color: var(--text-muted);
}

.empty__actions {
  margin-top: 18px;
  display: flex;
  gap: 10px;
}

@keyframes empty-dash {
  to {
    stroke-dashoffset: -24;
  }
}

@keyframes empty-blink {
  0%,
  100% {
    opacity: 0.15;
  }
  50% {
    opacity: 0.75;
  }
}
</style>
