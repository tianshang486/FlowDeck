import { createRouter, createWebHistory } from 'vue-router'
import type { RouteRecordRaw } from 'vue-router'
import i18n from '../i18n'

const routes: RouteRecordRaw[] = [
  {
    path: '/',
    name: 'dashboard',
    component: () => import('../views/DashboardView.vue'),
    meta: { titleKey: 'routes.dashboard' },
  },
  {
    path: '/failures',
    name: 'failures',
    component: () => import('../views/RecentFailuresView.vue'),
    meta: { titleKey: 'routes.failures' },
  },
  {
    path: '/pipelines',
    name: 'pipelines',
    component: () => import('../views/PipelinesView.vue'),
    meta: { titleKey: 'routes.pipelines' },
  },
  {
    path: '/pipelines/:id',
    name: 'pipeline-detail',
    component: () => import('../views/PipelineDetailView.vue'),
    meta: { titleKey: 'routes.pipelineDetail', sectionKey: 'routes.pipelines' },
  },
  {
    path: '/pipelines/:id/stats',
    name: 'pipeline-stats',
    component: () => import('../views/StatsView.vue'),
    meta: { titleKey: 'routes.stats', sectionKey: 'routes.pipelines' },
  },
  {
    path: '/runs/:runId',
    name: 'run-detail',
    component: () => import('../views/RunDetailView.vue'),
    meta: { titleKey: 'routes.runDetail', sectionKey: 'routes.pipelines' },
  },
  {
    path: '/ui-tasks',
    name: 'ui-tasks',
    component: () => import('../views/UiPipelinesView.vue'),
    meta: { titleKey: 'routes.uiTasks' },
  },
  {
    path: '/ui-tasks/new',
    name: 'ui-task-new',
    component: () => import('../views/UiTaskEditorView.vue'),
    meta: { titleKey: 'routes.uiTaskNew', sectionKey: 'routes.uiTasks' },
  },
  {
    path: '/ui-tasks/edit/:id',
    name: 'ui-task-edit',
    component: () => import('../views/UiTaskEditorView.vue'),
    meta: { titleKey: 'routes.uiTaskEdit', sectionKey: 'routes.uiTasks' },
  },
  {
    path: '/schedule-exceptions',
    name: 'schedule-exceptions',
    component: () => import('../views/ScheduleExceptionsView.vue'),
    meta: { titleKey: 'routes.scheduleExceptions' },
  },
  {
    path: '/notifications',
    name: 'notifications',
    component: () => import('../views/NotificationsView.vue'),
    meta: { titleKey: 'routes.notifications' },
  },
  {
    path: '/settings',
    name: 'settings',
    component: () => import('../views/SettingsView.vue'),
    meta: { titleKey: 'routes.settings' },
  },
  {
    path: '/:pathMatch(.*)*',
    redirect: '/',
  },
]

const router = createRouter({
  history: createWebHistory(),
  routes,
  scrollBehavior: () => ({ top: 0 }),
})

router.afterEach((to) => {
  const t = i18n.global.t
  const titleKey = to.meta.titleKey as string | undefined
  const sectionKey = to.meta.sectionKey as string | undefined
  // 面包屑 title/section 存翻译结果，语言切换后由 afterEach 重新生成（刷新页面）
  if (titleKey) {
    ;(to.meta as Record<string, unknown>).title = t(titleKey)
  }
  if (sectionKey) {
    ;(to.meta as Record<string, unknown>).section = t(sectionKey)
  }
  const title = to.meta.title as string | undefined
  document.title = title
    ? `FlowDeck · ${title}`
    : `FlowDeck · ${t('common.brand')}`
})

export default router
