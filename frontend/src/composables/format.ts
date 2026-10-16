/* ============================================================
   格式化工具：时间（带展示时区）/ 相对时间 / 时长 / 状态文案
   ------------------------------------------------------------
   展示时区（纯显示层转换，不改数据存储语义）：
   - server（默认）：按服务器墙钟显示（后端存 naive 本地时间，原样展示）；
   - utc：把服务器墙钟换算为 UTC 显示；
   - browser：按浏览器本地时区显示（Date 默认行为）。
   服务器 UTC 偏移由 /api/health 的 server_timezone 提供（App.vue 启动时注入）。
   ============================================================ */
import i18n from '../i18n'

export type DisplayTimezone = 'server' | 'utc' | 'browser'

const TZ_KEY = 'flowdeck-tz'
const TZ_OPTIONS: DisplayTimezone[] = ['server', 'utc', 'browser']

let displayTz: DisplayTimezone = readStoredTz()
/** 服务器相对 UTC 的分钟偏移（东八区=+480）；health 未返回前以浏览器兜底 */
let serverOffsetMinutes = -new Date().getTimezoneOffset()

function readStoredTz(): DisplayTimezone {
  try {
    const stored = localStorage.getItem(TZ_KEY) as DisplayTimezone | null
    if (stored && TZ_OPTIONS.includes(stored)) return stored
  } catch {
    /* localStorage 不可用时走默认 */
  }
  return 'server'
}

/** 设置展示时区并持久化（设置页调用） */
export function setDisplayTimezone(tz: DisplayTimezone): void {
  displayTz = tz
  try {
    localStorage.setItem(TZ_KEY, tz)
  } catch {
    /* 忽略持久化失败 */
  }
}

export function getDisplayTimezone(): DisplayTimezone {
  return displayTz
}

/** 注入服务器 UTC 偏移（health.server_timezone.utc_offset，如 "+0800"） */
export function setServerUtcOffset(utcOffset: string): void {
  const match = /^([+-])(\d{2})(\d{2})$/.exec(utcOffset || '')
  if (!match) return
  const sign = match[1] === '-' ? -1 : 1
  serverOffsetMinutes = sign * (Number(match[2]) * 60 + Number(match[3]))
}

export function serverTzLabel(): string {
  const minutes = serverOffsetMinutes
  const sign = minutes >= 0 ? '+' : '-'
  const abs = Math.abs(minutes)
  const hh = String(Math.floor(abs / 60)).padStart(2, '0')
  const mm = String(abs % 60).padStart(2, '0')
  return `UTC${sign}${hh}:${mm}`
}

/* ---------------- 解析 ---------------- */

const pad = (n: number) => String(n).padStart(2, '0')

interface Wall {
  y: number
  mo: number
  d: number
  h: number
  mi: number
  s: number
}

/** 从 ISO 串提取服务器墙钟分量（兼容带 T / 空格分隔、毫秒/微秒尾巴） */
function parseWall(iso: string): Wall | null {
  const match =
    /^(\d{4})-(\d{2})-(\d{2})[T ](\d{2}):(\d{2})(?::(\d{2})(?:\.\d+)?)?/.exec(iso)
  if (!match) return null
  return {
    y: Number(match[1]),
    mo: Number(match[2]),
    d: Number(match[3]),
    h: Number(match[4]),
    mi: Number(match[5]),
    s: Number(match[6] ?? 0),
  }
}

function hasZoneSuffix(iso: string): boolean {
  return /[zZ]$|[+-]\d{2}:?\d{2}$/.test(iso)
}

/**
 * 计算时间点的真实时刻（毫秒）与服务器墙钟分量。
 * - naive 串：真实时刻 = 服务器墙钟 - 服务器偏移；
 * - 带 tz 串：真实时刻由 Date 解析（本身带时区），墙钟分量 = 时刻 + 服务器偏移。
 */
function resolve(iso: string): { instantMs: number; wall: Wall } | null {
  const wall = parseWall(iso)
  if (!wall) return null

  if (hasZoneSuffix(iso)) {
    const date = new Date(iso)
    if (Number.isNaN(date.getTime())) return null
    const instantMs = date.getTime()
    // shifted 的分量必须用 getUTC* 提取：shifted 已被平移到「服务器墙钟当作 UTC」的时间轴上，
    // 若用本地 getter 会再叠加浏览器时区偏移（东八区浏览器下服务器时间被 +8h）
    const shifted = new Date(instantMs + serverOffsetMinutes * 60_000)
    return {
      instantMs,
      wall: {
        y: shifted.getUTCFullYear(),
        mo: shifted.getUTCMonth() + 1,
        d: shifted.getUTCDate(),
        h: shifted.getUTCHours(),
        mi: shifted.getUTCMinutes(),
        s: shifted.getUTCSeconds(),
      },
    }
  }

  // naive：按服务器墙钟理解，真实时刻 = wall（视作 UTC） - 偏移
  const asUtc = Date.UTC(wall.y, wall.mo - 1, wall.d, wall.h, wall.mi, wall.s)
  return { instantMs: asUtc - serverOffsetMinutes * 60_000, wall }
}

/** 按当前展示时区取「用于显示」的分量 */
function displayParts(wall: Wall, instantMs: number): Wall {
  if (displayTz === 'server') return wall
  const date = new Date(instantMs)
  if (displayTz === 'utc') {
    return {
      y: date.getUTCFullYear(),
      mo: date.getUTCMonth() + 1,
      d: date.getUTCDate(),
      h: date.getUTCHours(),
      mi: date.getUTCMinutes(),
      s: date.getUTCSeconds(),
    }
  }
  return {
    y: date.getFullYear(),
    mo: date.getMonth() + 1,
    d: date.getDate(),
    h: date.getHours(),
    mi: date.getMinutes(),
    s: date.getSeconds(),
  }
}

/* ---------------- 时间格式化 ---------------- */

function fmtWall(parts: Wall, withSeconds = true): string {
  const base = `${pad(parts.mo)}-${pad(parts.d)} ${pad(parts.h)}:${pad(parts.mi)}`
  return withSeconds ? `${base}:${pad(parts.s)}` : base
}

/** ISO → "MM-DD HH:mm:ss"（空值 → "—"） */
export function formatDateTime(iso: string | null | undefined): string {
  if (!iso) return '—'
  const resolved = resolve(iso)
  if (!resolved) return '—'
  return fmtWall(displayParts(resolved.wall, resolved.instantMs))
}

/** ISO → "YYYY-MM-DD" */
export function formatDate(iso: string | null | undefined): string {
  if (!iso) return '—'
  const resolved = resolve(iso)
  if (!resolved) return '—'
  const p = displayParts(resolved.wall, resolved.instantMs)
  return `${p.y}-${pad(p.mo)}-${pad(p.d)}`
}

/** ISO → 相对时间（按当前语言："刚刚 / N 分钟前 / N 小时后 / 昨天 HH:mm / …"） */
export function formatRelative(iso: string | null | undefined): string {
  if (!iso) return '—'
  const resolved = resolve(iso)
  if (!resolved) return '—'

  const t = i18n.global.t
  const diffMs = resolved.instantMs - Date.now()
  const absMinutes = Math.abs(diffMs) / 60_000
  const future = diffMs > 0

  if (absMinutes < 1) return future ? t('time.soon') : t('time.justNow')
  if (absMinutes < 60) {
    const minutes = Math.round(absMinutes)
    return future ? t('time.minutesLater', { n: minutes }) : t('time.minutesAgo', { n: minutes })
  }
  if (absMinutes < 60 * 24) {
    const hours = Math.round(absMinutes / 60)
    return future ? t('time.hoursLater', { n: hours }) : t('time.hoursAgo', { n: hours })
  }

  const parts = displayParts(resolved.wall, resolved.instantMs)
  const nowWall = displayParts(
    {
      y: new Date().getFullYear(),
      mo: new Date().getMonth() + 1,
      d: new Date().getDate(),
      h: 0,
      mi: 0,
      s: 0,
    },
    Date.now(),
  )
  const yesterday = new Date(nowWall.y, nowWall.mo - 1, nowWall.d - 1)
  if (
    !future &&
    parts.y === yesterday.getFullYear() &&
    parts.mo === yesterday.getMonth() + 1 &&
    parts.d === yesterday.getDate()
  ) {
    return t('time.yesterday', { time: `${pad(parts.h)}:${pad(parts.mi)}` })
  }

  return formatDateTime(iso)
}

/**
 * 秒 → 紧凑时长："2.4s" / "23s" / "1m23s" / "2h05m"（空值 → "—"）
 */
export function formatDuration(seconds: number | null | undefined): string {
  if (seconds === null || seconds === undefined || Number.isNaN(seconds)) return '—'
  if (seconds < 0) return '—'

  if (seconds < 1) return `${Math.round(seconds * 1000)}ms`
  if (seconds < 10) {
    const text = seconds.toFixed(1)
    return text.endsWith('.0') ? `${text.slice(0, -2)}s` : `${text}s`
  }
  if (seconds < 60) return `${Math.round(seconds)}s`

  const totalMinutes = Math.floor(seconds / 60)
  const restSeconds = Math.round(seconds % 60)
  if (totalMinutes < 60) {
    return restSeconds > 0 ? `${totalMinutes}m${pad(restSeconds)}s` : `${totalMinutes}m`
  }

  const hours = Math.floor(totalMinutes / 60)
  const restMinutes = totalMinutes % 60
  return restMinutes > 0 ? `${hours}h${pad(restMinutes)}m` : `${hours}h`
}

/** 状态文案（按当前语言） */
export function statusText(status: string | null | undefined): string {
  if (!status) return '—'
  const key = `status.${status}`
  const translated = i18n.global.t(key)
  // 词表缺失时回退原文（vue-i18n 对缺失 key 返回 key 本身）
  return translated === key ? status : translated
}

/** 字节数 → 人类可读体积 */
export function formatBytes(bytes: number | null | undefined): string {
  if (bytes === null || bytes === undefined || Number.isNaN(bytes) || bytes < 0) return '—'
  if (bytes < 1024) return `${bytes} B`
  const units = ['KB', 'MB', 'GB', 'TB']
  let value = bytes / 1024
  let unitIndex = 0
  while (value >= 1024 && unitIndex < units.length - 1) {
    value /= 1024
    unitIndex++
  }
  return `${value >= 100 ? Math.round(value) : value.toFixed(1)} ${units[unitIndex]}`
}

/** 数字千分位（大数值指标用，跟随当前语言） */
export function formatNumber(value: number | null | undefined): string {
  if (value === null || value === undefined || Number.isNaN(value)) return '—'
  return value.toLocaleString(currentLocaleValue())
}

function currentLocaleValue(): string {
  return (i18n.global.locale as unknown as { value: string }).value
}
