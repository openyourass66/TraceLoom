import { ref } from 'vue'
import { invoke } from '@tauri-apps/api/core'

export interface UpdateCheckResult {
  current_version: string
  latest_version: string
  has_update: boolean
  notes?: string
}

const AUTO_CHECK_KEY = 'zhiji.update.autoCheck'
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


export const updateInProgress = ref(false)
let checking: Promise<UpdateCheckResult> | undefined
export const availableUpdate = ref<UpdateCheckResult | null>(null)
export const updateDialogOpen = ref(false)

export async function checkAppUpdate(): Promise<UpdateCheckResult> {
  if (updateInProgress.value && availableUpdate.value) {
    updateDialogOpen.value = true
    return availableUpdate.value
  }
  checking ??= invoke<UpdateCheckResult>('check_update').finally(() => { checking = undefined })
  const result = await checking
  availableUpdate.value = result.has_update ? result : null
  if (!result.has_update) return result
  updateDialogOpen.value = true
  return result
}

export function describeUpdateError(): string {
  return '检查更新失败，请检查网络后重试。'
}
