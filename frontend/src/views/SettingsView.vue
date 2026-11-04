<script setup lang="ts">
/* ============================================================
   SettingsView：设置（路由 /settings）
   - 外观模式：暗色/浅色主题卡片（stores/theme）
   - 界面语言：中文 / English（i18n setLocale，localStorage 持久化）
   - 时间显示：服务器本地 / UTC / 跟随浏览器（format.ts 展示层转换）
   - 数据管理：保留天数在线修改（存 DB）、存储占用统计、立即清理
   - 服务配置：时区校验偏移 / CORS 来源 / Basic 认证（存 DB 即时生效，
     CORS 例外需重启）+ 启动级只读配置展示
   - 运行时信息：GET /api/health（版本 / 状态 / API 基址 / 服务器时区）
   - 关于
   ============================================================ */
import { computed, onMounted, onUnmounted, ref } from 'vue'
import { useI18n } from 'vue-i18n'
import {
  cleanupNow,
  getHealth,
  getStorageStats,
  getSystemSettings,
  testSmtp,
  updateSystemSettings,
} from '../api/client'
import type { HealthInfo, StartupConfig, StorageStats } from '../api/types'
import {
  formatBytes,
  formatDateTime,
  formatNumber,
  getDisplayTimezone,
  serverTzLabel,
  setDisplayTimezone,
} from '../composables/format'
import type { DisplayTimezone } from '../composables/format'
import { currentLocale, setLocale } from '../i18n'
import type { Locale } from '../i18n'
import { useThemeStore } from '../stores/theme'
import { useToast } from '../components/Toast'
import PageHeader from '../components/PageHeader.vue'
import Card from '../components/Card.vue'
import Spinner from '../components/Spinner.vue'
import Btn from '../components/Btn.vue'
import ToggleSwitch from '../components/notifications/ToggleSwitch.vue'

const { t } = useI18n()
const themeStore = useThemeStore()
const toast = useToast()

/* ---------------- 外观模式 ---------------- */

function pick(theme: 'dark' | 'light') {
  themeStore.set(theme)
  toast.success(theme === 'dark' ? t('theme.darkSwitched') : t('theme.lightSwitched'))
}

/* ---------------- 界面语言 ---------------- */

const langOptions: { value: Locale; nameKey: string; descKey: string }[] = [
  { value: 'zh-CN', nameKey: 'settings.langZh', descKey: 'settings.langZhDesc' },
  { value: 'en', nameKey: 'settings.langEn', descKey: 'settings.langEnDesc' },
]
const activeLocale = ref<Locale>(currentLocale())

function pickLocale(locale: Locale) {
  if (activeLocale.value === locale) return
  setLocale(locale)
  activeLocale.value = locale
  toast.success(t('settings.langSwitched'))
}

/* ---------------- 时间显示 ---------------- */

const tzOptions: { value: DisplayTimezone; nameKey: string; descKey: string }[] = [
  { value: 'server', nameKey: 'settings.tzServer', descKey: 'settings.tzServerDesc' },
  { value: 'utc', nameKey: 'settings.tzUtc', descKey: 'settings.tzUtcDesc' },
  { value: 'browser', nameKey: 'settings.tzBrowser', descKey: 'settings.tzBrowserDesc' },
]
const activeTz = ref<DisplayTimezone>(getDisplayTimezone())

async function pickTz(tz: DisplayTimezone) {
  if (activeTz.value === tz) return
  setDisplayTimezone(tz)
  activeTz.value = tz
  try {
    await updateSystemSettings({ display_tz: tz })
    toast.success(t('settings.tzApplied'))
  } catch {
    toast.error(t('common.operationFailed'))
  }
}

/** 服务器时区徽标：优先时区名（如「中国标准时间」），health 未返回时退回 UTC 偏移 */
const serverTzName = computed(() => health.value?.server_timezone?.name || serverTzLabel())

/* 实时时钟：按当前展示时区每秒跳动，直观确认「现在到底是几点」，防止时区选错 */
const nowTick = ref(Date.now())
let clockTimer: number | undefined
const nowText = computed(() => formatDateTime(new Date(nowTick.value).toISOString()))
const nowTzLabel = computed(() => {
  if (activeTz.value === 'utc') return 'UTC'
  if (activeTz.value === 'browser') {
    return Intl.DateTimeFormat().resolvedOptions().timeZone || 'Local'
  }
  return serverTzName.value
})

/* ---------------- 运行时信息 ---------------- */

const health = ref<HealthInfo | null>(null)
const healthLoading = ref(true)
const healthError = ref<string | null>(null)

async function loadHealth(): Promise<void> {
  healthLoading.value = true
  healthError.value = null
  try {
    health.value = await getHealth()
  } catch (error) {
    healthError.value = (error as Error).message || t('settings.healthFailed')
  } finally {
    healthLoading.value = false
  }
}

/* ---------------- 数据管理 ---------------- */

const stats = ref<StorageStats | null>(null)
const dataLoading = ref(true)
const dataError = ref<string | null>(null)

const retentionInput = ref<string>('')
const savingRetention = ref(false)
const cleaning = ref(false)
const cleanupDays = ref<string>('')

async function loadData(): Promise<void> {
  dataLoading.value = true
  dataError.value = null
  try {
    const [storage, settings] = await Promise.all([getStorageStats(), getSystemSettings()])
    stats.value = storage
    retentionInput.value = String(settings.retention_days)
    // 清理天数默认跟随保留天数；保留关闭（0）时给个有手感的默认 7 天
    cleanupDays.value = settings.retention_days > 0 ? String(settings.retention_days) : '7'
  } catch (error) {
    dataError.value = (error as Error).message || t('common.operationFailed')
  } finally {
    dataLoading.value = false
  }
}

const retentionValid = computed(() => /^\d+$/.test(String(retentionInput.value)))

async function saveRetention(): Promise<void> {
  if (!retentionValid.value) {
    toast.error(t('settings.retentionInvalid'))
    return
  }
  savingRetention.value = true
  try {
    const saved = await updateSystemSettings({
      retention_days: Number(String(retentionInput.value)),
    })
    retentionInput.value = String(saved.retention_days)
    toast.success(t('settings.retentionSaved'))
    stats.value = await getStorageStats()
  } catch (error) {
    toast.error((error as Error).message || t('common.operationFailed'))
  } finally {
    savingRetention.value = false
  }
}

const cleanupDaysValid = computed(
  () => /^\d+$/.test(String(cleanupDays.value)) && Number(String(cleanupDays.value)) >= 1,
)

async function runCleanup(): Promise<void> {
  if (!cleanupDaysValid.value) {
    toast.error(t('settings.cleanupDaysInvalid'))
    return
  }
  cleaning.value = true
  try {
    const result = await cleanupNow(Number(String(cleanupDays.value)))
    toast.success(
      t('settings.cleanupDone', { runs: result.deleted_runs, files: result.deleted_files }),
    )
    stats.value = await getStorageStats()
  } catch (error) {
    toast.error((error as Error).message || t('common.operationFailed'))
  } finally {
    cleaning.value = false
  }
}

/** 初始化：清空全部运行数据（days=0 = 全删，含未过期数据） */
const cleaningAll = ref(false)

async function runCleanupAll(): Promise<void> {
  if (!window.confirm(t('settings.cleanupAllConfirm'))) return
  cleaningAll.value = true
  try {
    const result = await cleanupNow(0)
    toast.success(
      t('settings.cleanupAllDone', { runs: result.deleted_runs, files: result.deleted_files }),
    )
    stats.value = await getStorageStats()
  } catch (error) {
    toast.error((error as Error).message || t('common.operationFailed'))
  } finally {
    cleaningAll.value = false
  }
}

/* ---------------- 服务配置（时区偏移 / CORS / Basic 认证） ---------------- */

const svcLoading = ref(true)
const svcError = ref<string | null>(null)
const offsetInput = ref<string>('')
const originsInput = ref<string>('')
const baseUrlInput = ref<string>('')
const learnedOrigin = ref<string>('')
const effectiveBaseUrl = ref<string>('')
const baseUrlSource = ref<'manual' | 'auto' | 'none'>('none')
const savingOffset = ref(false)
const savingOrigins = ref(false)
const savingBaseUrl = ref(false)
const startupConfig = ref<StartupConfig | null>(null)

const authEnabled = ref(false)
const authUsername = ref<string>('')
const authPassword = ref<string>('')
const authHasPassword = ref(false)
const authSource = ref<'db' | 'yaml' | 'none'>('none')
const savingAuth = ref(false)

async function loadServiceConfig(): Promise<void> {
  svcLoading.value = true
  svcError.value = null
  try {
    const s = await getSystemSettings()
    offsetInput.value = s.expected_utc_offset
    originsInput.value = s.allowed_origins.join('\n')
    baseUrlInput.value = s.base_url
    learnedOrigin.value = s.learned_origin
    effectiveBaseUrl.value = s.effective_base_url
    baseUrlSource.value = s.base_url_source
    startupConfig.value = s.startup_config
    authEnabled.value = s.auth.enabled
    authUsername.value = s.auth.username ?? ''
    authHasPassword.value = s.auth.has_password
    authSource.value = s.auth.source
  } catch (error) {
    svcError.value = (error as Error).message || t('common.operationFailed')
  } finally {
    svcLoading.value = false
  }
}

const OFFSET_RE = /^[+-]\d{2}:\d{2}$/
const offsetValid = computed(
  () => offsetInput.value.trim() === '' || OFFSET_RE.test(offsetInput.value.trim()),
)

async function saveOffset(): Promise<void> {
  if (!offsetValid.value) {
    toast.error(t('settings.offsetInvalid'))
    return
  }
  savingOffset.value = true
  try {
    const saved = await updateSystemSettings({ expected_utc_offset: offsetInput.value.trim() })
    offsetInput.value = saved.expected_utc_offset
    toast.success(t('settings.offsetSaved'))
    void loadHealth() // 时区告警徽标即时刷新
  } catch (error) {
    toast.error((error as Error).message || t('common.operationFailed'))
  } finally {
    savingOffset.value = false
  }
}

const ORIGIN_RE = /^(https?:\/\/[A-Za-z0-9.\-*]+(:\d+)?|\*)$/
const originLines = computed(() =>
  originsInput.value.split('\n').map((line) => line.trim()).filter(Boolean),
)
const originsValid = computed(
  () => originLines.value.length > 0 && originLines.value.every((line) => ORIGIN_RE.test(line)),
)

async function saveOrigins(): Promise<void> {
  if (!originsValid.value) {
    toast.error(t('settings.originsInvalid'))
    return
  }
  savingOrigins.value = true
  try {
    const saved = await updateSystemSettings({ allowed_origins: originLines.value })
    originsInput.value = saved.allowed_origins.join('\n')
    toast.success(t('settings.originsSaved'))
  } catch (error) {
    toast.error((error as Error).message || t('common.operationFailed'))
  } finally {
    savingOrigins.value = false
  }
}

/* 通知链接站点基地址：每台机器各自配置（存本机 SQLite 的 app_settings） */
const BASE_URL_RE = /^https?:\/\/[^\s?#]+/
const baseUrlValid = computed(() => {
  const value = baseUrlInput.value.trim()
  return !value || BASE_URL_RE.test(value)
})

const baseUrlSourceLabel = computed(() => {
  if (baseUrlSource.value === 'manual') return t('settings.baseUrlSourceManual')
  if (baseUrlSource.value === 'auto') return t('settings.baseUrlSourceAuto')
  return t('settings.baseUrlSourceNone')
})

const baseUrlSourceTone = computed(() => {
  if (baseUrlSource.value === 'manual') return 'fd-tag--success'
  if (baseUrlSource.value === 'auto') return 'fd-tag--info'
  return 'fd-tag--neutral'
})

async function saveBaseUrl(): Promise<void> {
  if (!baseUrlValid.value) {
    toast.error(t('settings.baseUrlInvalid'))
    return
  }
  savingBaseUrl.value = true
  try {
    const saved = await updateSystemSettings({ base_url: baseUrlInput.value.trim() })
    baseUrlInput.value = saved.base_url
    learnedOrigin.value = saved.learned_origin
    effectiveBaseUrl.value = saved.effective_base_url
    baseUrlSource.value = saved.base_url_source
    toast.success(
      saved.base_url ? t('settings.baseUrlSaved') : t('settings.baseUrlCleared'),
    )
  } catch (error) {
    toast.error((error as Error).message || t('common.operationFailed'))
  } finally {
    savingBaseUrl.value = false
  }
}

async function saveAuth(): Promise<void> {
  if (authEnabled.value && !authUsername.value.trim()) {
    toast.error(t('settings.authUserRequired'))
    return
  }
  if (authEnabled.value && !authHasPassword.value && !authPassword.value) {
    toast.error(t('settings.authPassRequired'))
    return
  }
  savingAuth.value = true
  try {
    const saved = await updateSystemSettings({
      auth: {
        enabled: authEnabled.value,
        username: authUsername.value.trim(),
        ...(authPassword.value ? { password: authPassword.value } : {}),
      },
    })
    authEnabled.value = saved.auth.enabled
    authUsername.value = saved.auth.username ?? ''
    authHasPassword.value = saved.auth.has_password
    authSource.value = saved.auth.source
    authPassword.value = ''
    toast.success(t('settings.authSaved'))
  } catch (error) {
    toast.error((error as Error).message || t('common.operationFailed'))
  } finally {
    savingAuth.value = false
  }
}

/* ---------------- SMTP 邮件（email 通知渠道总开关） ---------------- */

const smtpEnabled = ref(false)
const smtpHost = ref('')
const smtpPort = ref<string>('')
const smtpSecurity = ref<'ssl' | 'starttls' | 'none'>('ssl')
const smtpUsername = ref('')
const smtpPassword = ref('')
const smtpHasPassword = ref(false)
const smtpFrom = ref('')
const savingSmtp = ref(false)
const testRecipient = ref('')
const sendingTest = ref(false)

async function loadSmtp(): Promise<void> {
  try {
    const s = await getSystemSettings()
    smtpEnabled.value = s.smtp.enabled
    smtpHost.value = s.smtp.host ?? ''
    smtpPort.value = s.smtp.port != null ? String(s.smtp.port) : ''
    smtpSecurity.value = s.smtp.security ?? 'ssl'
    smtpUsername.value = s.smtp.username ?? ''
    smtpHasPassword.value = s.smtp.has_password
    smtpFrom.value = s.smtp.from_addr ?? ''
  } catch {
    /* 静默：SMTP 卡片非关键路径 */
  }
}

async function saveSmtp(): Promise<void> {
  if (smtpEnabled.value && !smtpHost.value.trim()) {
    toast.error(t('settings.smtpHostRequired'))
    return
  }
  if (smtpEnabled.value && !/^[^@\s]+@[^@\s]+\.[^@\s]+$/.test(smtpFrom.value.trim())) {
    toast.error(t('settings.smtpFromInvalid'))
    return
  }
  if (smtpEnabled.value && !smtpHasPassword.value && !smtpPassword.value) {
    toast.error(t('settings.smtpPassRequired'))
    return
  }
  savingSmtp.value = true
  try {
    const saved = await updateSystemSettings({
      smtp: {
        enabled: smtpEnabled.value,
        host: smtpHost.value.trim(),
        ...(smtpPort.value ? { port: Number(smtpPort.value) } : {}),
        security: smtpSecurity.value,
        username: smtpUsername.value.trim(),
        from_addr: smtpFrom.value.trim(),
        ...(smtpPassword.value ? { password: smtpPassword.value } : {}),
      },
    })
    smtpEnabled.value = saved.smtp.enabled
    smtpHost.value = saved.smtp.host ?? ''
    smtpPort.value = saved.smtp.port != null ? String(saved.smtp.port) : ''
    smtpSecurity.value = saved.smtp.security ?? 'ssl'
    smtpHasPassword.value = saved.smtp.has_password
    smtpFrom.value = saved.smtp.from_addr ?? ''
    smtpPassword.value = ''
    toast.success(t('settings.smtpSaved'))
  } catch (error) {
    toast.error((error as Error).message || t('common.operationFailed'))
  } finally {
    savingSmtp.value = false
  }
}

async function sendTestEmail(): Promise<void> {
  if (!/^[^@\s]+@[^@\s]+\.[^@\s]+$/.test(testRecipient.value.trim())) {
    toast.error(t('settings.smtpTestRecipientInvalid'))
    return
  }
  sendingTest.value = true
  try {
    await testSmtp(testRecipient.value.trim())
    toast.success(t('settings.smtpTestSent'))
  } catch (error) {
    toast.error((error as Error).message || t('settings.smtpTestFailed'))
  } finally {
    sendingTest.value = false
  }
}

onMounted(() => {
  void loadHealth()
  void loadData()
  void loadServiceConfig()
  void loadSmtp()
  clockTimer = window.setInterval(() => {
    nowTick.value = Date.now()
  }, 1000)
})

onUnmounted(() => {
  if (clockTimer !== undefined) window.clearInterval(clockTimer)
})

/* ---------------- 技术栈徽标 ---------------- */

const STACK = ['FastAPI', 'APScheduler', 'Vue 3', 'SQLite']
</script>

<template>
  <div>
    <PageHeader :title="t('settings.title')" :subtitle="t('settings.subtitle')" />

    <section class="grid-2">
      <!-- ======== 外观模式 ======== -->
      <Card
        :title="t('settings.appearanceTitle')"
        :subtitle="t('settings.appearanceDesc')"
        padded
      >
        <div class="option-cards">
          <button
            class="option-card"
            :class="{ 'option-card--active': themeStore.isDark }"
            @click="pick('dark')"
          >
            <span class="option-card__head">
              <span class="option-card__name">{{ t('theme.darkName') }}</span>
              <span v-if="themeStore.isDark" class="option-card__check">✓</span>
            </span>
            <span class="theme-option__swatch theme-option__swatch--dark">
              <span class="swatch-bar swatch-bar--a" />
              <span class="swatch-bar swatch-bar--b" />
              <span class="swatch-bar swatch-bar--c" />
            </span>
            <span class="option-card__desc">{{ t('theme.darkDesc') }}</span>
          </button>

          <button
            class="option-card"
            :class="{ 'option-card--active': !themeStore.isDark }"
            @click="pick('light')"
          >
            <span class="option-card__head">
              <span class="option-card__name">{{ t('theme.lightName') }}</span>
              <span v-if="!themeStore.isDark" class="option-card__check">✓</span>
            </span>
            <span class="theme-option__swatch theme-option__swatch--light">
              <span class="swatch-bar swatch-bar--a" />
              <span class="swatch-bar swatch-bar--b" />
              <span class="swatch-bar swatch-bar--c" />
            </span>
            <span class="option-card__desc">{{ t('theme.lightDesc') }}</span>
          </button>
        </div>
      </Card>

      <!-- ======== 界面语言 ======== -->
      <Card
        :title="t('settings.languageTitle')"
        :subtitle="t('settings.languageDesc')"
        padded
      >
        <div class="option-cards">
          <button
            v-for="opt in langOptions"
            :key="opt.value"
            class="option-card"
            :class="{ 'option-card--active': activeLocale === opt.value }"
            @click="pickLocale(opt.value)"
          >
            <span class="option-card__head">
              <span class="option-card__name">{{ t(opt.nameKey) }}</span>
              <span v-if="activeLocale === opt.value" class="option-card__check">✓</span>
            </span>
            <span class="option-card__desc">{{ t(opt.descKey) }}</span>
          </button>
        </div>
      </Card>
    </section>

    <section class="grid-2">
      <!-- ======== 时间显示 ======== -->
      <Card
        :title="t('settings.timezoneTitle')"
        :subtitle="t('settings.timezoneDesc')"
        padded
      >
        <div class="option-cards">
          <button
            v-for="opt in tzOptions"
            :key="opt.value"
            class="option-card"
            :class="{ 'option-card--active': activeTz === opt.value }"
            @click="pickTz(opt.value)"
          >
            <span class="option-card__head">
              <span class="option-card__name">
                {{ t(opt.nameKey) }}
                <code v-if="opt.value === 'server'" class="option-card__meta">{{ serverTzName }}</code>
              </span>
              <span v-if="activeTz === opt.value" class="option-card__check">✓</span>
            </span>
            <span class="option-card__desc">{{ t(opt.descKey) }}</span>
          </button>
        </div>

        <!-- 实时时钟：以当前选择的时区显示「现在几点」，防时区选错 -->
        <div class="tz-clock">
          <span class="tz-clock__label">{{ t('settings.nowLabel') }}</span>
          <span class="tz-clock__time">{{ nowText }}</span>
          <code class="tz-clock__badge">{{ nowTzLabel }}</code>
        </div>
      </Card>

      <!-- ======== 运行时信息 ======== -->
      <Card :title="t('settings.runtimeTitle')" :subtitle="t('settings.runtimeDesc')" padded>
        <div v-if="healthLoading" class="health-loading">
          <Spinner :size="15" /> {{ t('settings.fetchingHealth') }}
        </div>
        <div v-else-if="healthError" class="health-error">
          <p class="health-error__text">{{ healthError }}</p>
          <Btn size="sm" @click="loadHealth">{{ t('common.retry') }}</Btn>
        </div>
        <dl v-else class="runtime">
          <div class="runtime__row">
            <dt class="runtime__key">{{ t('settings.versionLabel') }}</dt>
            <dd class="runtime__value">
              <code class="runtime__version">v{{ health?.version ?? '—' }}</code>
            </dd>
          </div>
          <div class="runtime__row">
            <dt class="runtime__key">{{ t('settings.statusLabel') }}</dt>
            <dd class="runtime__value">
              <span
                class="runtime__status"
                :class="health?.status === 'ok' ? 'runtime__status--ok' : 'runtime__status--down'"
              >
                <span class="runtime__status-dot" />
                {{ health?.status === 'ok' ? t('settings.onlineLabel') : (health?.status ?? '—') }}
              </span>
            </dd>
          </div>
          <div class="runtime__row">
            <dt class="runtime__key">{{ t('settings.tzServerLabel') }}</dt>
            <dd class="runtime__value">
              <code class="runtime__version">{{ serverTzName }}</code>
              <span
                v-if="health?.timezone_mismatch"
                class="fd-tag danger"
                :title="t('settings.tzMismatchNote')"
              >{{ t('settings.tzMismatch') }}</span>
            </dd>
          </div>
          <div class="runtime__row">
            <dt class="runtime__key">{{ t('settings.apiBase') }}</dt>
            <dd class="runtime__value">
              <code class="runtime__version">/api</code>
              <span class="runtime__note">{{ t('settings.apiBaseNote') }}</span>
            </dd>
          </div>
        </dl>
      </Card>
    </section>

    <!-- ======== 数据管理（整行） ======== -->
    <section class="grid-1">
      <Card :title="t('settings.dataTitle')" :subtitle="t('settings.dataDesc')" padded>
        <div v-if="dataLoading" class="health-loading">
          <Spinner :size="15" /> {{ t('common.loading') }}
        </div>
        <div v-else-if="dataError" class="health-error">
          <p class="health-error__text">{{ dataError }}</p>
          <Btn size="sm" @click="loadData">{{ t('common.retry') }}</Btn>
        </div>
        <template v-else>
          <div class="data-grid">
            <!-- 保留策略 -->
            <div class="data-block">
              <label class="data-block__label" for="retention-input">
                {{ t('settings.retentionLabel') }}
              </label>
              <div class="retention-row">
                <input
                  id="retention-input"
                  v-model="retentionInput"
                  class="fd-input fd-input--surface fd-input--mono retention-input"
                  :class="{ 'retention-input--invalid': !retentionValid }"
                  type="number"
                  min="0"
                  step="1"
                  :placeholder="'90'"
                />
                <Btn variant="primary" :loading="savingRetention" @click="saveRetention">
                  {{ t('common.save') }}
                </Btn>
              </div>
              <p class="data-block__hint">{{ t('settings.retentionHint') }}</p>
            </div>

            <!-- 存储占用 -->
            <div class="data-block">
              <span class="data-block__label">{{ t('settings.storageTitle') }}</span>
              <div class="storage-stats">
                <div class="storage-stat">
                  <span class="storage-stat__key">{{ t('settings.storageLogs') }}</span>
                  <span class="storage-stat__value">
                    {{ formatBytes(stats?.dirs.logs.bytes) }}
                    <small class="storage-stat__files">{{ formatNumber(stats?.dirs.logs.files ?? 0) }}</small>
                  </span>
                </div>
                <div class="storage-stat">
                  <span class="storage-stat__key">{{ t('settings.storageData') }}</span>
                  <span class="storage-stat__value">
                    {{ formatBytes(stats?.dirs.data.bytes) }}
                    <small class="storage-stat__files">{{ formatNumber(stats?.dirs.data.files ?? 0) }}</small>
                  </span>
                </div>
                <div class="storage-stat">
                  <span class="storage-stat__key">{{ t('settings.storageTotal') }}</span>
                  <span class="storage-stat__value">
                    {{ formatBytes(stats?.dirs.total.bytes) }}
                    <small class="storage-stat__files">{{ formatNumber(stats?.dirs.total.files ?? 0) }}</small>
                  </span>
                </div>
                <div class="storage-stat">
                  <span class="storage-stat__key">{{ t('settings.storageRuns') }}</span>
                  <span class="storage-stat__value">{{ formatNumber(stats?.db_runs ?? 0) }}</span>
                </div>
                <div class="storage-stat">
                  <span class="storage-stat__key">{{ t('settings.storageExpired') }}</span>
                  <span
                    class="storage-stat__value"
                    :class="{ 'storage-stat__value--warn': (stats?.expired_runs ?? 0) > 0 }"
                  >
                    {{ formatNumber(stats?.expired_runs ?? 0) }}
                  </span>
                </div>
              </div>
            </div>

            <!-- 删除 N 天前数据（DB 与文件同步清理） -->
            <div class="data-block">
              <span class="data-block__label">{{ t('settings.cleanupDaysLabel') }}</span>
              <div class="cleanup-row">
                <input
                  v-model="cleanupDays"
                  class="fd-input fd-input--surface fd-input--mono cleanup-input"
                  :class="{ 'retention-input--invalid': !cleanupDaysValid }"
                  type="number"
                  min="1"
                  step="1"
                />
                <Btn variant="ghost" :loading="cleaning" @click="runCleanup">
                  {{ cleaning ? t('settings.cleaning') : t('settings.cleanupDaysBtn') }}
                </Btn>
                <Btn variant="danger" :loading="cleaningAll" @click="runCleanupAll">
                  {{ cleaningAll ? t('settings.cleaning') : t('settings.cleanupAllBtn') }}
                </Btn>
              </div>
              <p class="data-block__hint">{{ t('settings.cleanupDaysHint') }}</p>
            </div>
          </div>
        </template>
      </Card>
    </section>

    <!-- ======== 服务配置 ======== -->
    <section class="grid-2">
      <Card :title="t('settings.serviceTitle')" :subtitle="t('settings.serviceDesc')" padded>
        <div v-if="svcLoading" class="health-loading">
          <Spinner :size="15" /> {{ t('common.loading') }}
        </div>
        <div v-else-if="svcError" class="health-error">
          <p class="health-error__text">{{ svcError }}</p>
          <Btn size="sm" @click="loadServiceConfig">{{ t('common.retry') }}</Btn>
        </div>
        <template v-else>
          <div class="svc-block">
            <label class="data-block__label" for="offset-input">
              {{ t('settings.offsetLabel') }}
            </label>
            <div class="retention-row">
              <input
                id="offset-input"
                v-model="offsetInput"
                class="fd-input fd-input--surface fd-input--mono offset-input"
                :class="{ 'retention-input--invalid': !offsetValid }"
                type="text"
                placeholder="+08:00"
              />
              <Btn variant="primary" :loading="savingOffset" @click="saveOffset">
                {{ t('common.save') }}
              </Btn>
            </div>
            <p class="data-block__hint">{{ t('settings.offsetHint') }}</p>
          </div>

          <div class="svc-block">
            <label class="data-block__label" for="origins-input">
              {{ t('settings.originsLabel') }}
            </label>
            <textarea
              id="origins-input"
              v-model="originsInput"
              class="fd-input fd-input--surface fd-input--mono origins-input"
              :class="{ 'retention-input--invalid': !originsValid }"
              rows="4"
              spellcheck="false"
            />
            <div class="retention-row">
              <Btn variant="primary" :loading="savingOrigins" @click="saveOrigins">
                {{ t('common.save') }}
              </Btn>
            </div>
            <p class="data-block__hint">{{ t('settings.originsHint') }}</p>
          </div>

          <div class="svc-block">
            <span class="data-block__label">{{ t('settings.baseUrlEffectiveLabel') }}</span>
            <div class="storage-stat">
              <span class="storage-stat__key">{{ t('settings.baseUrlSourceLabel') }}</span>
              <span class="storage-stat__value">
                <span id="base-url-source" class="fd-tag" :class="baseUrlSourceTone">
                  {{ baseUrlSourceLabel }}
                </span>
              </span>
            </div>
            <div class="storage-stat">
              <span class="storage-stat__key">{{ t('settings.baseUrlEffectiveValue') }}</span>
              <span class="storage-stat__value">
                <code
                  id="effective-base-url"
                  :class="{ 'base-url-none': !effectiveBaseUrl }"
                >{{ effectiveBaseUrl || t('settings.baseUrlNone') }}</code>
              </span>
            </div>
            <p v-if="learnedOrigin" class="data-block__hint">
              {{ t('settings.baseUrlLearned', { url: learnedOrigin }) }}
            </p>

            <label class="data-block__label" for="base-url-input">
              {{ t('settings.baseUrlLabel') }}
            </label>
            <div class="retention-row">
              <input
                id="base-url-input"
                v-model="baseUrlInput"
                class="fd-input fd-input--surface fd-input--mono offset-input base-url-input"
                :class="{ 'retention-input--invalid': !baseUrlValid }"
                type="text"
                :placeholder="t('settings.baseUrlPlaceholder')"
              />
              <Btn variant="primary" :loading="savingBaseUrl" @click="saveBaseUrl">
                {{ t('common.save') }}
              </Btn>
            </div>
            <p class="data-block__hint">{{ t('settings.baseUrlHint') }}</p>
          </div>

          <div class="svc-block svc-block--readonly">
            <span class="data-block__label">{{ t('settings.startupLabel') }}</span>
            <div class="storage-stat">
              <span class="storage-stat__key">{{ t('settings.startupDbUrl') }}</span>
              <span class="storage-stat__value">{{ startupConfig?.database_url ?? '—' }}</span>
            </div>
            <div class="storage-stat">
              <span class="storage-stat__key">{{ t('settings.startupStorageDir') }}</span>
              <span class="storage-stat__value">{{ startupConfig?.storage_dir ?? '—' }}</span>
            </div>
            <div class="storage-stat">
              <span class="storage-stat__key">{{ t('settings.startupTrustProxy') }}</span>
              <span class="storage-stat__value">
                {{ startupConfig?.trust_proxy_headers
                  ? t('settings.startupTrustProxyOn')
                  : t('settings.startupTrustProxyOff') }}
              </span>
            </div>
          </div>
        </template>
      </Card>

      <!-- ======== Basic 认证 ======== -->
      <Card :title="t('settings.authTitle')" :subtitle="t('settings.authDesc')" padded>
        <div class="svc-block">
          <div class="auth-toggle-row">
            <ToggleSwitch v-model="authEnabled" />
            <span class="auth-toggle-row__label">{{ t('settings.authEnable') }}</span>
          </div>
          <div class="retention-row">
            <input
              v-model="authUsername"
              class="fd-input fd-input--surface auth-input"
              type="text"
              :placeholder="t('settings.authUsernamePlaceholder')"
              autocomplete="off"
            />
          </div>
          <div class="retention-row">
            <input
              v-model="authPassword"
              class="fd-input fd-input--surface auth-input"
              type="password"
              :placeholder="t('settings.authPasswordPlaceholder')"
              autocomplete="new-password"
            />
          </div>
          <div class="retention-row">
            <Btn variant="primary" :loading="savingAuth" @click="saveAuth">
              {{ t('common.save') }}
            </Btn>
          </div>
          <p class="data-block__hint">
            {{ authEnabled ? t('settings.authBrowserNote') : t('settings.authOpenNote') }}
          </p>
          <p v-if="authSource === 'yaml'" class="data-block__hint">
            {{ t('settings.authSourceYaml') }}
          </p>
        </div>
      </Card>
    </section>

    <section class="grid-1 grid-2--below">
      <!-- ======== SMTP 邮件（email 通知渠道总开关） ======== -->
      <Card
        :title="t('settings.smtpTitle')"
        :subtitle="t('settings.smtpDesc')"
        padded
      >
        <div class="svc-block">
          <div class="auth-toggle-row">
            <ToggleSwitch v-model="smtpEnabled" />
            <span class="auth-toggle-row__label">{{ t('settings.smtpEnable') }}</span>
            <span
              class="fd-tag"
              :class="smtpEnabled ? 'fd-tag--success' : 'fd-tag--neutral'"
            >
              {{ smtpEnabled ? t('settings.smtpStateOn') : t('settings.smtpStateOff') }}
            </span>
          </div>

          <template v-if="smtpEnabled">
            <div class="smtp-grid">
              <label class="smtp-field">
                <span class="data-block__label">{{ t('settings.smtpHost') }}</span>
                <input
                  v-model="smtpHost"
                  class="fd-input fd-input--surface auth-input smtp-input"
                  type="text"
                  placeholder="smtp.qq.com"
                />
              </label>
              <label class="smtp-field">
                <span class="data-block__label">{{ t('settings.smtpPort') }}</span>
                <input
                  v-model="smtpPort"
                  class="fd-input fd-input--surface auth-input auth-input--sm"
                  type="number"
                  min="1"
                  max="65535"
                  :placeholder="smtpSecurity === 'ssl' ? '465' : smtpSecurity === 'starttls' ? '587' : '25'"
                />
              </label>
              <label class="smtp-field">
                <span class="data-block__label">{{ t('settings.smtpSecurity') }}</span>
                <select v-model="smtpSecurity" class="fd-input fd-input--surface auth-input">
                  <option value="ssl">{{ t('settings.smtpSecuritySsl') }}</option>
                  <option value="starttls">{{ t('settings.smtpSecurityStarttls') }}</option>
                  <option value="none">{{ t('settings.smtpSecurityNone') }}</option>
                </select>
              </label>
            </div>

            <div class="smtp-grid">
              <label class="smtp-field">
                <span class="data-block__label">{{ t('settings.smtpUsername') }}</span>
                <input
                  v-model="smtpUsername"
                  class="fd-input fd-input--surface auth-input smtp-input"
                  type="text"
                  :placeholder="t('settings.smtpUsernamePlaceholder')"
                  autocomplete="off"
                />
              </label>
              <label class="smtp-field">
                <span class="data-block__label">{{ t('settings.smtpPassword') }}</span>
                <input
                  v-model="smtpPassword"
                  class="fd-input fd-input--surface auth-input smtp-input"
                  type="password"
                  :placeholder="smtpHasPassword ? t('settings.smtpPasswordKeep') : t('settings.smtpPasswordPlaceholder')"
                  autocomplete="new-password"
                />
              </label>
              <label class="smtp-field">
                <span class="data-block__label">{{ t('settings.smtpFrom') }}</span>
                <input
                  v-model="smtpFrom"
                  class="fd-input fd-input--surface auth-input smtp-input"
                  type="text"
                  placeholder="me@example.com"
                />
              </label>
            </div>
          </template>

          <div class="retention-row">
            <Btn variant="primary" :loading="savingSmtp" @click="saveSmtp">
              {{ t('common.save') }}
            </Btn>
            <template v-if="smtpEnabled">
              <input
                v-model="testRecipient"
                class="fd-input fd-input--surface auth-input smtp-input"
                type="text"
                :placeholder="t('settings.smtpTestPlaceholder')"
              />
              <Btn variant="ghost" :loading="sendingTest" @click="sendTestEmail">
                {{ t('settings.smtpTestBtn') }}
              </Btn>
            </template>
          </div>
          <p class="data-block__hint">{{ t('settings.smtpHint') }}</p>
        </div>
      </Card>
    </section>

    <section class="grid-1 grid-2--below">
      <!-- ======== 关于 ======== -->
      <Card :title="t('settings.aboutTitle')" padded>
        <div class="about">
          <p class="about__pitch">{{ t('settings.aboutPitch') }}</p>
          <div class="about__stack">
            <span v-for="item in STACK" :key="item" class="about__chip">{{ item }}</span>
          </div>
          <p class="about__note">{{ t('settings.aboutNote') }}</p>
        </div>
      </Card>
    </section>
  </div>
</template>

<style scoped>
.grid-1 {
  display: grid;
  grid-template-columns: 1fr;
  gap: 16px;
  margin-bottom: 16px;
  align-items: start;
}

.grid-2--below {
  margin-bottom: 0;
}

/* ---------- 选项卡片（主题 / 语言 / 时区通用） ---------- */

.option-cards {
  display: grid;
  grid-template-columns: repeat(auto-fit, minmax(200px, 1fr));
  gap: 14px;
}

.option-card {
  display: flex;
  flex-direction: column;
  align-items: flex-start;
  gap: 8px;
  padding: 14px 16px;
  background: var(--surface-2);
  border: 1px solid var(--border);
  border-radius: var(--radius-md);
  cursor: pointer;
  text-align: left;
  transition:
    border-color var(--transition-fast),
    box-shadow var(--transition-fast),
    transform var(--transition-base);
}

.option-card:hover {
  transform: translateY(-2px);
}

.option-card--active {
  border-color: var(--accent-line);
  box-shadow: var(--shadow-glow);
}

.option-card--active .option-card__name {
  color: var(--accent);
}

.option-card__head {
  display: flex;
  align-items: center;
  justify-content: space-between;
  width: 100%;
  gap: 8px;
}

.option-card__name {
  font-family: var(--font-display);
  font-size: 14px;
  font-weight: 600;
  color: var(--text-strong);
  display: inline-flex;
  align-items: center;
  gap: 8px;
}

.option-card__meta {
  font-size: 11.5px;
  color: var(--text-muted);
  background: var(--surface);
  border: 1px solid var(--border);
  padding: 1px 7px;
  font-weight: 400;
}

.option-card__check {
  flex: none;
  width: 20px;
  height: 20px;
  display: inline-flex;
  align-items: center;
  justify-content: center;
  border-radius: 50%;
  background: var(--accent);
  color: var(--accent-contrast);
  font-size: 11px;
  font-weight: 700;
}

.option-card__desc {
  font-size: 12px;
  color: var(--text-muted);
}

/* 主题预览色板（保留原设计） */

.theme-option__swatch {
  width: 100%;
  height: 48px;
  border-radius: var(--radius-sm);
  border: 1px solid var(--border);
  display: flex;
  flex-direction: column;
  justify-content: center;
  gap: 7px;
  padding: 0 14px;
}

.theme-option__swatch--dark {
  background: #0a0e16;
}

.theme-option__swatch--light {
  background: #f5f2ea;
}

.swatch-bar {
  height: 5px;
  border-radius: 3px;
}

.swatch-bar--a {
  width: 55%;
  background: #f5a524;
}

.swatch-bar--b {
  width: 85%;
  background: #38d1e6;
  opacity: 0.85;
}

.swatch-bar--c {
  width: 38%;
  background: #8b96a8;
  opacity: 0.6;
}

/* ---------- 运行时信息 ---------- */

.health-loading {
  display: flex;
  align-items: center;
  gap: 8px;
  padding: 18px 0;
  color: var(--text-muted);
  font-size: 13px;
}

.health-error {
  display: flex;
  flex-direction: column;
  align-items: flex-start;
  gap: 10px;
}

.health-error__text {
  font-size: 13px;
  color: var(--danger);
}

.runtime {
  display: flex;
  flex-direction: column;
}

.runtime__row {
  display: flex;
  align-items: center;
  gap: 16px;
  padding: 10px 0;
  border-bottom: 1px solid var(--border);
}

.runtime__row:last-child {
  border-bottom: none;
}

.runtime__key {
  flex: none;
  width: 90px;
  font-size: 12.5px;
  color: var(--text-muted);
}

.runtime__value {
  display: flex;
  align-items: center;
  gap: 8px;
  min-width: 0;
}

.runtime__version {
  font-size: 13px;
  color: var(--info);
  background: var(--info-soft);
  border-color: rgba(56, 209, 230, 0.25);
  padding: 2px 9px;
}

.runtime__note {
  font-size: 12px;
  color: var(--text-faint);
}

.runtime__status {
  display: inline-flex;
  align-items: center;
  gap: 8px;
  font-size: 13px;
  font-weight: 500;
}

.runtime__status-dot {
  width: 8px;
  height: 8px;
  border-radius: 50%;
}

.runtime__status--ok {
  color: var(--success);
}

.runtime__status--ok .runtime__status-dot {
  background: var(--success);
  animation: fd-pulse 2.4s ease-out infinite;
}

.runtime__status--down {
  color: var(--danger);
}

.runtime__status--down .runtime__status-dot {
  background: var(--danger);
}

/* ---------- 数据管理 ---------- */

.data-grid {
  display: grid;
  grid-template-columns: repeat(auto-fit, minmax(240px, 1fr));
  gap: 24px;
  align-items: start;
}

.data-block {
  display: flex;
  flex-direction: column;
  gap: 10px;
}

.data-block__label {
  font-size: 12px;
  font-weight: 600;
  letter-spacing: 0.06em;
  color: var(--text-muted);
  text-transform: uppercase;
}

.data-block__hint {
  font-size: 12px;
  line-height: 1.7;
  color: var(--text-faint);
}

.retention-row {
  display: flex;
  align-items: center;
  gap: 10px;
}

/* 尺寸微调：底子在 .fd-input（styles/shared.css） */
.retention-input {
  width: 110px;
  padding: 7px 12px;
  color: var(--text-strong);
  font-size: 13px;
}

.retention-input--invalid {
  border-color: var(--danger);
}

/* 隐藏 number input 的上下调节箭头（保留天数手输即可） */
.retention-input::-webkit-outer-spin-button,
.retention-input::-webkit-inner-spin-button {
  appearance: none;
  margin: 0;
}

.retention-input {
  appearance: textfield;
  -moz-appearance: textfield;
}

.storage-stats {
  display: flex;
  flex-direction: column;
}

.storage-stat {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 12px;
  padding: 7px 0;
  border-bottom: 1px dashed var(--border);
}

.storage-stat:last-child {
  border-bottom: none;
}

.storage-stat__key {
  font-size: 12.5px;
  color: var(--text-muted);
}

.storage-stat__value {
  font-family: var(--font-mono, monospace);
  font-size: 13px;
  font-weight: 600;
  color: var(--text-strong);
  display: inline-flex;
  align-items: baseline;
  gap: 7px;
}

.storage-stat__files {
  font-size: 11px;
  font-weight: 400;
  color: var(--text-faint);
}

.storage-stat__value--warn {
  color: var(--warning);
}

.cleanup-row {
  display: flex;
  align-items: center;
  gap: 10px;
}

.cleanup-input {
  width: 90px;
}

/* ---------- 服务配置 ---------- */

.svc-block {
  display: flex;
  flex-direction: column;
  gap: 10px;
}

.svc-block + .svc-block {
  margin-top: 20px;
}

.svc-block--readonly {
  padding-top: 14px;
  border-top: 1px dashed var(--border);
}

.offset-input {
  width: 120px;
  padding: 7px 12px;
  color: var(--text-strong);
  font-size: 13px;
}

.base-url-input {
  width: 320px;
}

.base-url-none {
  color: var(--text-secondary);
}

.origins-input {
  width: 100%;
  resize: vertical;
  padding: 8px 12px;
  color: var(--text-strong);
  line-height: 1.7;
}

.auth-toggle-row {
  display: flex;
  align-items: center;
  gap: 10px;
}

.auth-toggle-row__label {
  font-size: 13px;
  font-weight: 500;
  color: var(--text-strong);
}

.auth-input {
  width: 220px;
  padding: 7px 12px;
  color: var(--text-strong);
  font-size: 13px;
}

.auth-input--sm {
  width: 110px;
}

/* SMTP 表单网格 */
.smtp-grid {
  display: grid;
  grid-template-columns: repeat(auto-fit, minmax(180px, 1fr));
  gap: 12px;
}

.smtp-field {
  display: flex;
  flex-direction: column;
  gap: 6px;
}

.smtp-input {
  width: 100%;
}

/* ---------- 实时时钟（时间显示分区） ---------- */

.tz-clock {
  display: flex;
  align-items: baseline;
  gap: 12px;
  margin-top: 16px;
  padding-top: 14px;
  border-top: 1px dashed var(--border);
}

.tz-clock__label {
  font-size: 12.5px;
  color: var(--text-muted);
}

.tz-clock__time {
  font-family: var(--font-mono);
  font-size: 24px;
  font-weight: 600;
  color: var(--text-strong);
  font-variant-numeric: tabular-nums;
  letter-spacing: 0.02em;
}

.tz-clock__badge {
  font-family: var(--font-mono);
  font-size: 11.5px;
  color: var(--accent);
  background: var(--accent-soft);
  border: 1px solid var(--accent-line);
  border-radius: var(--radius-pill);
  padding: 1px 9px;
}

/* ---------- 关于 ---------- */

.about {
  display: flex;
  flex-direction: column;
  gap: 14px;
}

.about__pitch {
  font-size: 13.5px;
  line-height: 1.8;
  color: var(--text);
}

.about__stack {
  display: flex;
  flex-wrap: wrap;
  gap: 8px;
}

.about__chip {
  display: inline-flex;
  align-items: center;
  padding: 3px 13px;
  border-radius: var(--radius-pill);
  border: 1px solid var(--border-strong);
  background: var(--surface-2);
  font-family: var(--font-display);
  font-size: 12.5px;
  letter-spacing: 0.03em;
  color: var(--text);
  transition:
    border-color var(--transition-fast),
    color var(--transition-fast),
    box-shadow var(--transition-fast);
}

.about__chip:hover {
  border-color: var(--accent-line);
  color: var(--accent);
  box-shadow: var(--shadow-glow);
}

.about__note {
  font-size: 12.5px;
  line-height: 1.75;
  color: var(--text-muted);
}
</style>
