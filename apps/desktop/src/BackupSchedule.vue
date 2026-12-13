<script setup lang="ts">
import { onBeforeUnmount, onMounted, ref } from 'vue'
import { backupSchedule, isWorkspaceError, type BackupScheduleStatus } from './workspace'

const emit = defineEmits<{ close: [] }>()
const dialog = ref<HTMLDialogElement | null>(null)
const state = ref<BackupScheduleStatus | null>(null)
const includePrivate = ref(false)
const configuring = ref(false)
const busy = ref(false)
const error = ref('')
let timer: ReturnType<typeof setInterval>

async function perform(action: 'status' | 'enable' | 'disable'): Promise<void> {
  if (busy.value) return
  busy.value = true
  error.value = ''
  try {
    const result = await backupSchedule(action, action === 'enable' ? includePrivate.value : undefined)
    if (result) {
      state.value = result
      if (action !== 'status') configuring.value = false
    }
  } catch (cause) {
    error.value = isWorkspaceError(cause, 'BACKUP_PATH_INVALID')
      ? '请选择资料库以外的本地文件夹。'
      : '无法更新自动备份状态，请检查资料库后重试。'
  } finally {
    busy.value = false
  }
}

function configure(): void {
  includePrivate.value = false
  configuring.value = true
}

onMounted(() => {
  dialog.value?.showModal()
  void perform('status')
  timer = setInterval(() => {
    if (!configuring.value) void perform('status')
  }, 5000)
})
onBeforeUnmount(() => clearInterval(timer))
</script>

<template>
  <Teleport to="body">
    <dialog ref="dialog" class="confirmation-dialog" aria-labelledby="backup-schedule-title"
      @cancel="busy && $event.preventDefault()" @close="emit('close')">
      <header class="dialog__header">
        <h2 id="backup-schedule-title">自动备份</h2>
        <button type="button" class="button" :disabled="busy" @click="dialog?.close()">关闭</button>
      </header>
      <div class="dialog__body backup-schedule-body">
        <p v-if="error" role="alert">{{ error }}</p>
        <p>启用后，知迹运行期间每天保存一份完整备份。备份文件保存在你选择的文件夹中。</p>
        <template v-if="state?.enabled">
          <p>保存位置 {{ state.parent }}</p>
          <p>{{ state.include_private ? '已授权备份私密资料' : '发现私密资料时暂停备份' }}</p>
          <p v-if="state.last_error === 'PRIVATE_CONFIRMATION_REQUIRED'" role="status">发现私密资料，等待你更新备份授权。</p>
          <p v-else-if="state.last_error" role="status">上次备份失败。请检查保存位置、磁盘空间和原件。</p>
          <p v-else-if="state.last_path" role="status">上次备份 {{ state.last_path }}</p>
          <p v-else role="status">等待首次备份。</p>
        </template>
        <template v-if="configuring">
          <label><input v-model="includePrivate" type="checkbox" :disabled="busy" />允许完整备份包含私密资料。备份文件采用未加密的 ZIP 格式。</label>
          <div class="backup-schedule-actions">
            <button type="button" class="button button--primary" :disabled="busy" @click="perform('enable')">选择文件夹并启用</button>
            <button type="button" class="button" :disabled="busy" @click="configuring = false">取消</button>
          </div>
        </template>
        <div v-else class="backup-schedule-actions">
          <button type="button" class="button button--primary" :disabled="busy || !state" @click="configure">{{ state?.enabled ? '调整设置' : '设置自动备份' }}</button>
          <button v-if="state?.enabled" type="button" class="button" :disabled="busy" @click="perform('disable')">关闭自动备份</button>
        </div>
      </div>
    </dialog>
  </Teleport>
</template>

<style scoped>
.backup-schedule-body { overflow-wrap: anywhere; }
.backup-schedule-actions { display: flex; flex-wrap: wrap; gap: .5rem; margin-top: .75rem; }
</style>
