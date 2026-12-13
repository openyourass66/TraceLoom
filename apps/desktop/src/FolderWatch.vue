<script setup lang="ts">
import { nextTick, onBeforeUnmount, onMounted, ref, watch } from 'vue'
import { folderWatch, isWorkspaceError, type FolderWatchStatus } from './workspace'

const props = defineProps<{ open: boolean }>()
const emit = defineEmits<{ close: []; active: [boolean]; imported: [] }>()
const dialog = ref<HTMLDialogElement | null>(null)
const state = ref<FolderWatchStatus | null>(null)
const busy = ref(false)
const error = ref('')
let timer: ReturnType<typeof setInterval>
let disposed = false

async function perform(action: Parameters<typeof folderWatch>[0]) {
  if (busy.value) return
  busy.value = true
  if (action !== 'status') error.value = ''
  try {
    const result = await folderWatch(action)
    if (!result || disposed) return
    if (result.enabled && result.imported > (state.value?.enabled ? state.value.imported : 0)) {
      emit('imported')
    }
    state.value = result
    emit('active', result.enabled)
    if (action === 'status') error.value = ''
  } catch (cause) {
    error.value = isWorkspaceError(cause, 'IMPORT_FOLDER_TOO_LARGE')
      ? '支持的文件超过 5000 个，请选择较小的子目录。'
      : action === 'start' ? '无法启用。请选择资料库外可读取的真实文件夹。' : '无法更新监控状态，请重试。'
  } finally {
    busy.value = false
  }
}

watch(() => props.open, async open => {
  if (!open) return
  await nextTick()
  dialog.value?.showModal()
  void perform('status')
}, { immediate: true })

onMounted(() => {
  if (!props.open) void perform('status')
  timer = setInterval(() => {
    if (state.value?.enabled) void perform('status')
  }, 5000)
})
onBeforeUnmount(() => {
  disposed = true
  clearInterval(timer)
})
</script>

<template>
  <Teleport to="body">
    <dialog v-if="open" ref="dialog" class="confirmation-dialog" aria-labelledby="watch-title"
      @cancel="busy && $event.preventDefault()" @close="emit('close')">
      <header class="dialog__header">
        <h2 id="watch-title">文件夹监控</h2>
        <button class="button" :disabled="busy" @click="dialog?.close()">关闭</button>
      </header>
      <div class="dialog__body">
        <p v-if="error" role="alert">{{ error }}</p>
        <p>每 15 秒检查所选文件夹及子目录。现有和新增的支持文件稳定后自动导入为私人资料，内容相同会跳过。</p>
        <p>修改后另存一份，删除源文件会保留库中资料。关闭面板后继续监控，切换资料库或退出知迹后停止。</p>
        <template v-if="state?.enabled">
          <p style="overflow-wrap: anywhere">{{ state.path }}</p>
          <p v-if="state.last_error" role="alert">{{ state.last_error === 'too_many' ? '文件超过 5000 个，请减少文件。' : '扫描未完成，请检查文件夹和读取权限。' }}稍后自动重试。</p>
          <p v-else>最近扫描 {{ new Date(state.last_scan).toLocaleTimeString() }}</p>
          <p role="status">待处理 {{ state.pending }} · 已导入 {{ state.imported }} · 重复 {{ state.duplicates }} · 失败 {{ state.failed }} 次</p>
          <p v-if="state.restore_needed">有 {{ state.restore_needed }} 次匹配废纸篓中的原件，请手动恢复。</p>
          <p v-if="state.failed">检查文件格式、大小和权限后，点击立即扫描重试。</p>
          <div class="watch-actions">
            <button class="button button--primary" :disabled="busy" @click="perform('scan')">立即扫描</button>
            <button class="button" :disabled="busy" @click="perform('stop')">停止监控</button>
          </div>
        </template>
        <button v-else class="button button--primary" :disabled="busy" @click="perform('start')">选择文件夹并启用</button>
      </div>
    </dialog>
  </Teleport>
</template>

<style scoped>
.watch-actions { display: flex; flex-wrap: wrap; gap: .5rem; margin-top: .75rem; }
</style>
