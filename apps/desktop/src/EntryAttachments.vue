<script setup lang="ts">
import { onBeforeUnmount, onMounted, ref } from 'vue'
import {
  addAttachments, listAttachments, removeAttachment, saveAttachment,
  type AttachmentResult, type EntryAttachment,
} from './workspace'

const props = defineProps<{ entryId: string; ready: boolean; readOnly?: boolean }>()
const emit = defineEmits<{ busy: [boolean]; confirmRemove: [EntryAttachment] }>()
const attachments = ref<EntryAttachment[]>([])
const results = ref<AttachmentResult[]>([])
const loading = ref(false)
const busy = ref(false)
const error = ref('')
const message = ref('')

const failureText: Record<string, string> = {
  not_a_file: '文件已不存在',
  file_too_large: '文件超过 512 MiB',
  original_conflict: '原件校验失败',
  attachment_write_failed: '无法保存，可重新选择文件重试',
}

function formatSize(bytes: number): string {
  if (bytes < 1024) return `${bytes} B`
  if (bytes < 1024 * 1024) return `${(bytes / 1024).toFixed(1)} KiB`
  return `${(bytes / (1024 * 1024)).toFixed(1)} MiB`
}

async function refresh(): Promise<void> {
  loading.value = true
  try {
    attachments.value = await listAttachments(props.entryId)
  } catch {
    error.value = '无法读取附件列表。'
  } finally {
    loading.value = false
  }
}

async function run(operation: () => Promise<void>, failure: string): Promise<void> {
  if (busy.value || !props.ready) return
  busy.value = true
  emit('busy', true)
  error.value = ''
  message.value = ''
  try {
    await operation()
  } catch {
    error.value = failure
  } finally {
    busy.value = false
    emit('busy', false)
  }
}

function add(): void {
  void run(async () => {
    const result = await addAttachments(props.entryId)
    if (!result) return
    results.value = result.filter((item) => item.status !== 'added')
    message.value = `已添加 ${result.length - results.value.length} 个附件。`
    await refresh()
  }, '无法添加附件。')
}

function save(item: EntryAttachment): void {
  void run(async () => {
    if (await saveAttachment(props.entryId, item)) message.value = `已另存「${item.name}」。`
  }, '另存失败，请检查保存位置和原件是否可用。')
}

function remove(item: EntryAttachment): void {
  void run(async () => {
    await removeAttachment(props.entryId, item.id)
    attachments.value = attachments.value.filter((entry) => entry.id !== item.id)
    message.value = `已移除「${item.name}」。`
  }, '无法移除附件。')
}

function retry(): void {
  error.value = ''
  void refresh()
}

onMounted(() => void refresh())
onBeforeUnmount(() => { if (busy.value) emit('busy', false) })
defineExpose({ remove })
</script>

<template>
  <section class="entry-attachments" aria-label="附件" :aria-busy="busy || loading">
    <header>
      <h3>附件</h3>
      <button v-if="!readOnly" type="button" class="button" :disabled="!ready || busy || loading" @click="add">添加附件…</button>
    </header>
    <p v-if="loading || busy" role="status">正在处理附件…</p>
    <p v-if="error" role="alert">{{ error }} <button type="button" class="command-button" :disabled="busy || loading || !ready" @click="retry">刷新列表</button></p>
    <p v-if="message" role="status">{{ message }}</p>
    <ul v-if="attachments.length" class="attached-files">
      <li v-for="item in attachments" :key="item.id">
        <span class="attachment-name">{{ item.name }} <small>{{ item.original ? '原件 · ' : '' }}{{ formatSize(item.byte_size) }}</small></span>
        <button type="button" class="button" :disabled="!ready || busy" :aria-label="`另存 ${item.name}`" @click="save(item)">另存…</button>
        <button v-if="!readOnly && !item.original" type="button" class="button" :disabled="!ready || busy" :aria-label="`移除 ${item.name}`" @click="emit('confirmRemove', item)">移除…</button>
      </li>
    </ul>
    <ul v-if="results.length" class="attachment-results">
      <li v-for="(result, index) in results" :key="index">
        {{ result.name }} · {{ result.status === 'duplicate' ? '已附在此条目' : failureText[result.detail ?? ''] || '添加失败' }}
      </li>
    </ul>
  </section>
</template>

<style scoped>
.entry-attachments { border-top: 1px solid var(--line); padding-top: .75rem; margin-top: 1.5rem; }
.entry-attachments header, .attached-files li { display: flex; flex-wrap: wrap; align-items: center; gap: .35rem; }
.entry-attachments h3 { font-size: 1rem; margin: 0 auto 0 0; }
.entry-attachments p, .attachment-results { font-size: .85rem; }
.attached-files { list-style: none; padding: 0; margin: .35rem 0 0; }
.attached-files li { padding: .4rem 0; border-bottom: 1px solid var(--line); }
.attachment-name { flex: 1 1 10rem; min-width: 0; overflow-wrap: anywhere; }
.attachment-name small { color: var(--muted); }
</style>
