<script setup lang="ts">
import { invoke } from '@tauri-apps/api/core'
import { onBeforeUnmount, onMounted, ref } from 'vue'
import {
  addAttachments, listAttachments, removeAttachment, saveAttachment,
  type AttachmentResult, type EntryAttachment,
} from './workspace'

const props = defineProps<{ entryId: string; ready: boolean; readOnly?: boolean }>()
const emit = defineEmits<{ busy: [boolean]; confirmRemove: [EntryAttachment]; append: [string] }>()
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

const labels = { ocr: '文字识别', transcribe: '语音转写', subtitles: '提取字幕' }
type Mode = keyof typeof labels
const selected = ref<{ item: EntryAttachment; mode: Mode }>()
const output = ref('')
const tools = ref<Record<string, boolean>>({})
const requirements = {
  ocr: ['tesseract'], subtitles: ['ffmpeg'], transcribe: ['ffmpeg', 'whisper', 'model'],
}
function modes(item: EntryAttachment): Mode[] {
  if (/\.(pdf|png|jpe?g|tiff?|webp|bmp|gif)$/i.test(item.name)) return ['ocr']
  if (/\.(mp4|mov|mkv|webm|avi|m4v)$/i.test(item.name)) return ['subtitles', 'transcribe']
  return /\.(wav|mp3|m4a|flac|ogg|aac|opus)$/i.test(item.name) ? ['transcribe'] : []
}
function choose(item: EntryAttachment, mode: Mode) {
  void run(async () => {
    const status = await invoke<{ tools: Record<string, boolean> }>('workspace_extension', { action: 'media_status' })
    tools.value = status.tools
    selected.value = { item, mode }
    output.value = ''
    const needed = mode === 'ocr' && tools.value.windows_ocr ? [] : [...requirements[mode]]
    if (/\.pdf$/i.test(item.name)) needed.push('pdftoppm')
    const missing = needed.filter(name => !tools.value[name]).map(name => name === 'model' ? 'ZHIJI_WHISPER_MODEL 模型路径' : name === 'whisper' ? 'whisper-cli' : name)
    if (missing.length) error.value = '缺少本机组件或配置：' + missing.join('、') + '。配置后重启知迹。'
  }, '无法检查本机组件。')
}
function extract() {
  const job = selected.value
  if (!job) return
  void run(async () => {
    try {
      const result = await invoke<{ text: string; seconds: number; count: number }>('workspace_extension', {
        action: 'media', data: { entry_id: props.entryId, attachment_id: job.item.id, mode: job.mode },
      })
      output.value = result.text
      message.value = '耗时 ' + result.seconds + ' 秒，本次会话已完成 ' + result.count + ' 次' + labels[job.mode] + '。'
    } catch (cause) {
      error.value = cause === 'MEDIA_NO_TEXT' ? '没有可提取的文字或字幕。' : cause === 'MEDIA_LIMIT'
        ? '处理超时或内容超出限制。' : '提取失败，请检查工具、语言包、媒体格式和原件。'
    }
  }, '无法读取附件。')
}
function append() {
  if (!selected.value || !output.value.trim()) return
  emit('append', '\n\n## ' + labels[selected.value.mode] + ' · ' + selected.value.item.name + '\n\n' + output.value)
  selected.value = undefined
  output.value = ''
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
        <template v-if="!readOnly">
          <button v-for="mode in modes(item)" :key="mode" type="button" class="button"
            :disabled="busy || !ready" @click="choose(item, mode)">{{ labels[mode] }}</button>
        </template>
        <button type="button" class="button" :disabled="!ready || busy" :aria-label="`另存 ${item.name}`" @click="save(item)">另存…</button>
        <button v-if="!readOnly && !item.original" type="button" class="button" :disabled="!ready || busy" :aria-label="`移除 ${item.name}`" @click="emit('confirmRemove', item)">移除…</button>
      </li>
    </ul>
    <section v-if="selected" class="media-preview">
      <strong>{{ labels[selected.mode] }} · {{ selected.item.name }}</strong>
      <p>仅在本机处理，会临时解密原件，结束后清理。PDF 最多处理前 50 页，音视频最多前 2 小时。追加到正文后沿用条目的隐私设置。</p>
      <textarea v-if="output" v-model="output" aria-label="提取结果" rows="7" style="width:100%"></textarea>
      <button v-if="output" type="button" class="button button--primary" @click="append">追加到草稿</button>
      <button v-else type="button" class="button" :disabled="busy || !ready" @click="extract">开始本地处理</button>
      <button type="button" class="button" :disabled="busy" @click="selected = undefined; output = ''">关闭</button>
    </section>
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
