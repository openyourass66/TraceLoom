import { invoke } from '@tauri-apps/api/core'

export interface UpdateCheckResult {
  current_version: string
  latest_version: string
  has_update: boolean
  title: string
  notes: string
  release_url: string
  download_url: string | null
  published_at: string | null
}

const AUTO_CHECK_KEY = 'zhiji.update.autoCheck'
const DISMISSED_VERSION_KEY = 'zhiji.update.dismissedVersion'
const LAST_CHECK_AT_KEY = 'zhiji.update.lastCheckAt'
const AUTO_CHECK_INTERVAL_MS = 12 * 60 * 60 * 1000

export function getAutoCheckUpdate(): boolean {
  try {
    const raw = localStorage.getItem(AUTO_CHECK_KEY)
    return raw === null ? true : raw === '1'
  } catch {
    return true
  }
}

export function setAutoCheckUpdate(enabled: boolean): void {
  try {
    localStorage.setItem(AUTO_CHECK_KEY, enabled ? '1' : '0')
  } catch {
    // 忽略本地存储不可用
  }
}

export function getDismissedUpdateVersion(): string {
  try {
    return localStorage.getItem(DISMISSED_VERSION_KEY) ?? ''
  } catch {
    return ''
  }
}

export function dismissUpdateVersion(version: string): void {
  try {
    localStorage.setItem(DISMISSED_VERSION_KEY, version)
  } catch {
    // 忽略本地存储不可用
  }
}

export function shouldAutoCheckNow(): boolean {
  if (!getAutoCheckUpdate()) return false
  try {
    const raw = localStorage.getItem(LAST_CHECK_AT_KEY)
    if (!raw) return true
    const last = Number(raw)
    if (!Number.isFinite(last)) return true
    return Date.now() - last >= AUTO_CHECK_INTERVAL_MS
  } catch {
    return true
  }
}

export function markCheckedNow(): void {
  try {
    localStorage.setItem(LAST_CHECK_AT_KEY, String(Date.now()))
  } catch {
    // 忽略本地存储不可用
  }
}

export async function checkAppUpdate(): Promise<UpdateCheckResult> {
  const result = await invoke<UpdateCheckResult>('app_check_update')
  markCheckedNow()
  return result
}

export async function openUpdateUrl(url: string): Promise<void> {
  await invoke('app_open_update_url', { url })
}

export function describeUpdateError(cause: unknown): string {
  const text = cause instanceof Error ? cause.message : String(cause)
  if (text.includes('UPDATE_RATE_LIMITED')) return 'GitHub 接口请求过于频繁，请稍后再试。'
  if (text.includes('UPDATE_NETWORK_ERROR')) return '无法连接 GitHub 检查更新，请检查网络后重试。'
  if (text.includes('UPDATE_URL_INVALID')) return '更新链接无效。'
  return '检查更新失败，请稍后重试。'
}
