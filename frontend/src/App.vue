<script setup lang="ts">
import { computed, onMounted, ref } from 'vue'
import { useRoute } from 'vue-router'
import { useI18n } from 'vue-i18n'
import { NConfigProvider } from 'naive-ui'
import { getHealth, getSystemSettings } from './api/client'
import type { HealthInfo } from './api/types'
import { setDisplayTimezone, setServerUtcOffset } from './composables/format'
import { useNaiveTheme } from './composables/naiveTheme'
import { useAppStore } from './stores/app'
import { useThemeStore } from './stores/theme'
import { ToastHost } from './components/Toast'

const route = useRoute()
const { t } = useI18n()
const themeStore = useThemeStore()
const appStore = useAppStore()
/* naive-ui 全局主题（N 系组件全站共用，abstract 不渲染包裹 DOM） */
const naive = useNaiveTheme()

/* ---------------- 导航 ---------------- */

interface NavItem {
  labelKey: string
  to: string
  /** 高亮匹配：前缀或精确 */
  match: (path: string) => boolean
  icon: string
}

const navItems: NavItem[] = [
  {
    labelKey: 'nav.dashboard',
    to: '/',
    match: (path) => path === '/',
    icon: 'gauge',
  },
  {
    labelKey: 'nav.failures',
    to: '/failures',
    match: (path) => path.startsWith('/failures'),
    icon: 'alert',
  },
  {
    labelKey: 'nav.pipelines',
    to: '/pipelines',
    match: (path) => path.startsWith('/pipelines') || path.startsWith('/runs'),
    icon: 'flow',
  },
  {
    labelKey: 'nav.uiTasks',
    to: '/ui-tasks',
    match: (path) => path.startsWith('/ui-tasks'),
    icon: 'db',
  },
  {
    labelKey: 'nav.downtime',
    to: '/schedule-exceptions',
    match: (path) => path.startsWith('/schedule-exceptions'),
    icon: 'calendar',
  },
  {
    labelKey: 'nav.notifications',
    to: '/notifications',
    match: (path) => path.startsWith('/notifications'),
    icon: 'bell',
  },
  {
    labelKey: 'nav.settings',
    to: '/settings',
    match: (path) => path.startsWith('/settings'),
    icon: 'gear',
  },
]

const currentPath = computed(() => route.path)

function isNavActive(item: NavItem): boolean {
  return item.match(currentPath.value)
}

/* 面包屑：控制台 / 段落 / 页标题（控制台与段落可点击回退） */
const crumbSection = computed(() => (route.meta.section as string | undefined) ?? '')
const crumbTitle = computed(() => (route.meta.title as string | undefined) ?? '')
/* 段落对应列表页路径：按 sectionKey 匹配侧栏导航项（如 运行详情 → 流水线列表）
   注意 meta.sectionKey 用 routes.* 命名空间，导航项 labelKey 是 nav.*，需换前缀 */
const crumbSectionTo = computed(() => {
  const sectionKey = route.meta.sectionKey as string | undefined
  if (!sectionKey) return ''
  const navKey = sectionKey.replace(/^routes\./, 'nav.')
  return navItems.find((item) => item.labelKey === navKey)?.to ?? ''
})

/* ---------------- 主题切换 ---------------- */

const themeIcon = computed(() =>
  themeStore.isDark
    ? 'M12 3 V6.5 M12 17.5 V21 M3 12 H6.5 M17.5 12 H21 M5.6 5.6 L8 8 M16 16 L18.4 18.4 M18.4 5.6 L16 8 M8 16 L5.6 18.4 M12 8.5 A3.5 3.5 0 1 0 12 15.5 A3.5 3.5 0 1 0 12 8.5'
    : 'M20.5 14.5 A8.5 8.5 0 1 1 9.5 3.5 A7 7 0 0 0 20.5 14.5',
)

const themeToggleTitle = computed(() => (themeStore.isDark ? t('theme.toLight') : t('theme.toDark')))

function toggleTheme() {
  themeStore.toggle()
}

/* ---------------- 后端健康状态（侧栏底部）+ 服务器时区注入 ---------------- */

const health = ref<HealthInfo | null>(null)
const healthOk = ref<boolean | null>(null)

onMounted(async () => {
  try {
    health.value = await getHealth()
    healthOk.value = health.value?.status === 'ok'
    // 服务器 UTC 偏移注入展示时区换算（format.ts）
    if (health.value?.server_timezone?.utc_offset) {
      setServerUtcOffset(health.value.server_timezone.utc_offset)
    }
  } catch {
    healthOk.value = false
  }
  // 展示时区以 DB 设置为准（DB=事实源，localStorage 仅作启动前的即时缓存）
  try {
    const appSettings = await getSystemSettings()
    if (appSettings.display_tz) setDisplayTimezone(appSettings.display_tz)
  } catch {
    /* 设置接口失败时沿用本地缓存 */
  }
})
</script>

<template>
  <NConfigProvider
    abstract
    :theme="naive.theme.value"
    :theme-overrides="naive.themeOverrides.value"
    :locale="naive.locale.value"
    :date-locale="naive.dateLocale.value"
  >
  <div class="app-shell">
    <!-- ======== 侧边栏 ======== -->
    <aside class="sidebar">
      <!-- 品牌区：自绘 SVG monogram（琥珀） -->
      <div class="sidebar__brand">
        <svg class="brand-mark" viewBox="0 0 36 36" fill="none" aria-hidden="true">
          <defs>
            <linearGradient id="fd-amber" x1="4" y1="4" x2="32" y2="32" gradientUnits="userSpaceOnUse">
              <stop offset="0" stop-color="#F5A524" />
              <stop offset="1" stop-color="#FFC24D" />
            </linearGradient>
          </defs>
          <rect x="1.5" y="1.5" width="33" height="33" rx="9" stroke="url(#fd-amber)" stroke-width="2" />
          <path d="M9 12.5 h9" stroke="url(#fd-amber)" stroke-width="2.6" stroke-linecap="round" />
          <path d="M13 18 h13" stroke="#38D1E6" stroke-width="2.6" stroke-linecap="round" opacity="0.9" />
          <path d="M9 23.5 h7" stroke="url(#fd-amber)" stroke-width="2.6" stroke-linecap="round" opacity="0.55" />
          <circle cx="27.5" cy="23.5" r="1.6" fill="#F5A524" />
        </svg>
        <div class="brand-text">
          <span class="brand-name">FlowDeck</span>
          <span class="brand-tag">{{ t('common.brand') }}</span>
        </div>
      </div>

      <!-- 导航 -->
      <nav class="sidebar__nav">
        <RouterLink
          v-for="item in navItems"
          :key="item.to"
          :to="item.to"
          class="nav-item"
          :class="{ 'nav-item--active': isNavActive(item) }"
        >
          <!-- 内联 SVG 图标 -->
          <svg
            v-if="item.icon === 'gauge'"
            class="nav-item__icon"
            viewBox="0 0 24 24"
            fill="none"
            stroke="currentColor"
            stroke-width="1.7"
            stroke-linecap="round"
          >
            <path d="M4.5 17.5 A 8.5 8.5 0 1 1 19.5 17.5" />
            <path d="M12 13.5 L 15.5 9.5" />
            <circle cx="12" cy="14.5" r="1.6" />
          </svg>
          <svg
            v-else-if="item.icon === 'alert'"
            class="nav-item__icon"
            viewBox="0 0 24 24"
            fill="none"
            stroke="currentColor"
            stroke-width="1.7"
            stroke-linecap="round"
            stroke-linejoin="round"
          >
            <path d="M12 3.5 L21 20 H3 Z" />
            <path d="M12 9.5 V 14" />
            <circle cx="12" cy="17" r="0.9" fill="currentColor" stroke="none" />
          </svg>
          <svg
            v-else-if="item.icon === 'flow'"
            class="nav-item__icon"
            viewBox="0 0 24 24"
            fill="none"
            stroke="currentColor"
            stroke-width="1.7"
            stroke-linecap="round"
          >
            <rect x="3" y="9.5" width="5.5" height="5" rx="1.5" />
            <rect x="15.5" y="4" width="5.5" height="5" rx="1.5" />
            <rect x="15.5" y="15" width="5.5" height="5" rx="1.5" />
            <path d="M8.5 12 H 12 M12 12 C 13.5 12 13.5 6.5 15.5 6.5 M12 12 C 13.5 12 13.5 17.5 15.5 17.5" />
          </svg>
          <svg
            v-else-if="item.icon === 'bell'"
            class="nav-item__icon"
            viewBox="0 0 24 24"
            fill="none"
            stroke="currentColor"
            stroke-width="1.7"
            stroke-linecap="round"
          >
            <path d="M6 16 V 11 A 6 6 0 1 1 18 11 V 16 L 19.5 18.5 H 4.5 Z" />
            <path d="M10 21.5 A 2.2 2.2 0 0 0 14 21.5" />
          </svg>
          <svg
            v-else-if="item.icon === 'db'"
            class="nav-item__icon"
            viewBox="0 0 24 24"
            fill="none"
            stroke="currentColor"
            stroke-width="1.7"
            stroke-linecap="round"
          >
            <ellipse cx="12" cy="5.6" rx="7.4" ry="2.7" />
            <path d="M4.6 5.6 V 18.4 A 7.4 2.7 0 0 0 19.4 18.4 V 5.6" />
            <path d="M4.6 12 A 7.4 2.7 0 0 0 19.4 12" />
          </svg>
          <svg
            v-else-if="item.icon === 'calendar'"
            class="nav-item__icon"
            viewBox="0 0 24 24"
            fill="none"
            stroke="currentColor"
            stroke-width="1.7"
            stroke-linecap="round"
          >
            <rect x="3.5" y="5" width="17" height="15.5" rx="2" />
            <path d="M3.5 9.5 H 20.5" />
            <path d="M8 2.8 V 6.5 M16 2.8 V 6.5" />
            <path d="M7.5 13.5 H 9.5 M11 13.5 H 13 M14.5 13.5 H 16.5 M7.5 17 H 9.5 M11 17 H 13" />
          </svg>
          <svg
            v-else-if="item.icon === 'gear'"
            class="nav-item__icon"
            viewBox="0 0 24 24"
            fill="none"
            stroke="currentColor"
            stroke-width="1.7"
            stroke-linecap="round"
            stroke-linejoin="round"
          >
            <circle cx="12" cy="12" r="3" />
            <path d="M12.22 2h-.44a2 2 0 0 0-2 2v.18a2 2 0 0 1-1 1.73l-.43.25a2 2 0 0 1-2 0l-.15-.08a2 2 0 0 0-2.73.73l-.22.38a2 2 0 0 0 .73 2.73l.15.1a2 2 0 0 1 1 1.72v.51a2 2 0 0 1-1 1.74l-.15.09a2 2 0 0 0-.73 2.73l.22.38a2 2 0 0 0 2.73.73l.15-.08a2 2 0 0 1 2 0l.43.25a2 2 0 0 1 1 1.73V20a2 2 0 0 0 2 2h.44a2 2 0 0 0 2-2v-.18a2 2 0 0 1 1-1.73l.43-.25a2 2 0 0 1 2 0l.15.08a2 2 0 0 0 2.73-.73l.22-.39a2 2 0 0 0-.73-2.73l-.15-.08a2 2 0 0 1-1-1.74v-.5a2 2 0 0 1 1-1.74l.15-.09a2 2 0 0 0 .73-2.73l-.22-.38a2 2 0 0 0-2.73-.73l-.15.08a2 2 0 0 1-2 0l-.43-.25a2 2 0 0 1-1-1.73V4a2 2 0 0 0-2-2z" />
          </svg>
          <span class="nav-item__label">{{ t(item.labelKey) }}</span>
        </RouterLink>
      </nav>

      <!-- 健康状态（底部） -->
      <div class="sidebar__footer">
        <div class="health" :class="healthOk === null ? 'health--unknown' : healthOk ? 'health--ok' : 'health--down'">
          <span class="health__dot" />
          <span class="health__label">
            {{ healthOk === null ? t('health.checking') : healthOk ? t('health.online') : t('health.offline') }}
          </span>
          <span v-if="health?.version" class="health__version">v{{ health.version }}</span>
        </div>
      </div>
    </aside>

    <!-- ======== 主区 ======== -->
    <div class="main">
      <!-- 全局加载指示条 -->
      <div class="loading-bar" :class="{ 'loading-bar--on': appStore.loading }" aria-hidden="true" />

      <header class="topbar">
        <div class="topbar__crumb">
          <RouterLink class="topbar__root topbar__link" to="/">{{ t('common.console') }}</RouterLink>
          <template v-if="crumbSection">
            <span class="topbar__sep">/</span>
            <RouterLink v-if="crumbSectionTo" class="topbar__section topbar__link" :to="crumbSectionTo">
              {{ crumbSection }}
            </RouterLink>
            <span v-else class="topbar__section">{{ crumbSection }}</span>
          </template>
          <span class="topbar__sep">/</span>
          <h1 class="topbar__title">{{ crumbTitle }}</h1>
        </div>

        <button
          class="theme-toggle"
          :aria-label="themeToggleTitle"
          :title="themeToggleTitle"
          @click="toggleTheme"
        >
          <svg
            viewBox="0 0 24 24"
            fill="none"
            stroke="currentColor"
            stroke-width="1.7"
            stroke-linecap="round"
            stroke-linejoin="round"
          >
            <path :d="themeIcon" />
          </svg>
        </button>
      </header>

      <main class="page">
        <RouterView v-slot="{ Component }">
          <Transition name="page" mode="out-in">
            <component :is="Component" />
          </Transition>
        </RouterView>
      </main>
    </div>

    <!-- 全局 Toast -->
    <ToastHost />
  </div>
  </NConfigProvider>
</template>

<style scoped>
.app-shell {
  display: flex;
  min-height: 100vh;
}

/* ================= 侧边栏 ================= */
.sidebar {
  position: fixed;
  inset: 0 auto 0 0;
  width: var(--sidebar-width);
  display: flex;
  flex-direction: column;
  background: var(--surface);
  border-right: 1px solid var(--border);
  box-shadow: var(--card-inset);
  z-index: 10;
}

.sidebar__brand {
  display: flex;
  align-items: center;
  gap: 11px;
  padding: 18px 18px 16px;
  border-bottom: 1px solid var(--border);
}

.brand-mark {
  width: 36px;
  height: 36px;
  flex: none;
}

.brand-text {
  display: flex;
  flex-direction: column;
  line-height: 1.25;
}

.brand-name {
  font-family: var(--font-display);
  font-size: 17px;
  font-weight: 700;
  letter-spacing: 0.03em;
  color: var(--text-strong);
}

.brand-tag {
  font-size: 10px;
  letter-spacing: 0.24em;
  color: var(--text-faint);
  margin-top: 2px;
}

.sidebar__nav {
  flex: 1;
  padding: 12px 10px;
  display: flex;
  flex-direction: column;
  gap: 2px;
  overflow-y: auto;
}

.nav-item {
  position: relative;
  display: flex;
  align-items: center;
  gap: 11px;
  padding: 9px 12px;
  border-radius: var(--radius-md);
  color: var(--text-muted);
  font-size: 13.5px;
  transition:
    color var(--transition-fast),
    background var(--transition-fast);
}

.nav-item:hover {
  color: var(--text);
  background: var(--surface-2);
}

.nav-item__icon {
  width: 18px;
  height: 18px;
  flex: none;
}

.nav-item__label {
  font-weight: 500;
}

/* 当前路由高亮：琥珀左条 + 文字 */
.nav-item--active {
  color: var(--accent);
  background: var(--accent-soft);
}

.nav-item--active::before {
  content: '';
  position: absolute;
  left: -10px;
  top: 8px;
  bottom: 8px;
  width: 3px;
  border-radius: 2px;
  background: var(--accent);
  box-shadow: 0 0 10px rgba(245, 165, 36, 0.5);
}

.nav-item--active:hover {
  color: var(--accent-strong);
  background: var(--accent-soft);
}

/* 健康状态 */
.sidebar__footer {
  padding: 14px 18px;
  border-top: 1px solid var(--border);
}

.health {
  display: flex;
  align-items: center;
  gap: 8px;
  font-size: 12px;
  color: var(--text-muted);
}

.health__dot {
  flex: none;
  width: 8px;
  height: 8px;
  border-radius: 50%;
  background: var(--text-faint);
}

.health--ok .health__dot {
  background: var(--success);
  animation: fd-pulse 2.4s ease-out infinite;
}

.health--ok .health__label {
  color: var(--success);
}

.health--down .health__dot {
  background: var(--danger);
}

.health--down .health__label {
  color: var(--danger);
}

.health__version {
  margin-left: auto;
  font-family: var(--font-mono);
  font-size: 11px;
  color: var(--text-faint);
}

/* ================= 主区 ================= */
.main {
  flex: 1;
  min-width: 0;
  margin-left: var(--sidebar-width);
  display: flex;
  flex-direction: column;
}

/* 顶栏 */
.topbar {
  position: sticky;
  top: 0;
  z-index: var(--z-topbar);
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 16px;
  height: var(--topbar-height);
  padding: 0 28px;
  background: var(--bg);
  background: color-mix(in srgb, var(--bg) 86%, transparent);
  backdrop-filter: blur(8px);
  -webkit-backdrop-filter: blur(8px);
  border-bottom: 1px solid var(--border);
}

.topbar__crumb {
  display: flex;
  align-items: baseline;
  gap: 8px;
  min-width: 0;
  font-size: 13px;
}

.topbar__root,
.topbar__section {
  color: var(--text-faint);
  letter-spacing: 0.04em;
}

/* 可点击的面包屑层级：hover 提亮提示可回退 */
.topbar__link {
  text-decoration: none;
  transition: color var(--transition-fast);
}

.topbar__link:hover {
  color: var(--accent);
}

.topbar__sep {
  color: var(--text-faint);
  opacity: 0.6;
}

.topbar__title {
  font-family: var(--font-display);
  font-size: 15px;
  font-weight: 600;
  letter-spacing: 0.03em;
  color: var(--text-strong);
}

/* 主题切换按钮 */
.theme-toggle {
  display: flex;
  align-items: center;
  justify-content: center;
  width: 34px;
  height: 34px;
  border: 1px solid var(--border-strong);
  border-radius: var(--radius-md);
  background: var(--surface);
  color: var(--text-muted);
  cursor: pointer;
  transition: var(--transition-fast);
}

.theme-toggle:hover {
  color: var(--accent);
  border-color: var(--accent-line);
  box-shadow: var(--shadow-glow);
}

.theme-toggle svg {
  width: 17px;
  height: 17px;
}

/* 全局加载条（琥珀微光） */
.loading-bar {
  position: fixed;
  top: 0;
  left: var(--sidebar-width);
  right: 0;
  height: 2px;
  z-index: calc(var(--z-topbar) + 1);
  background: linear-gradient(
    90deg,
    transparent,
    var(--accent) 30%,
    var(--accent-strong) 50%,
    var(--accent) 70%,
    transparent
  );
  background-size: 200% 100%;
  opacity: 0;
  transition: opacity 160ms ease;
  pointer-events: none;
}

.loading-bar--on {
  opacity: 1;
  animation: loading-sweep 1.1s var(--ease-out) infinite;
}

@keyframes loading-sweep {
  from {
    background-position: 120% 0;
  }
  to {
    background-position: -120% 0;
  }
}
</style>
