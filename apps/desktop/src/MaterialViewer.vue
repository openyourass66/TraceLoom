<script setup lang="ts">
import { computed, onMounted, ref, watch } from 'vue'
import NavIcon from './NavIcon.vue'
import type { MaterialDetails } from './workspace'
import { materialContentUrl } from './workspace'

const props = defineProps<{
  material: MaterialDetails
  title: string
  extractedText?: string
  folderPath?: string
  readOnly?: boolean
}>()

const emit = defineEmits<{ importMaterial: [] }>()
const failed = ref(false)
const zoomed = ref(false)
const loading = ref(true)
const src = computed(() => materialContentUrl(props.material.entry_id))

function reset(): void {
  failed.value = false
  loading.value = ['image', 'pdf', 'audio', 'video'].includes(props.material.type)
  zoomed.value = false
}

watch(() => props.material.entry_id, reset)
onMounted(reset)

function ready(): void {
  loading.value = false
  failed.value = false
}

function unavailable(): void {
  loading.value = false
  failed.value = true
}

function formatSize(bytes: number): string {
  if (bytes < 1024) return `${bytes} B`
  if (bytes < 1024 * 1024) return `${(bytes / 1024).toFixed(1)} KiB`
  return `${(bytes / (1024 * 1024)).toFixed(1)} MiB`
}

const kindLabel = computed(() => ({
  image: '图片',
  pdf: 'PDF',
  audio: '音频',
  video: '视频',
  word: 'Word 文档',
  spreadsheet: 'Excel 表格',
  text: '文本',
  file: '文件',
})[props.material.type])
</script>

<template>
  <section class="material-viewer" :aria-busy="loading" :aria-label="`${kindLabel}查看器`">
    <header class="material-viewer__header">
      <div>
        <p class="kicker">{{ kindLabel }} · {{ material.storage === 'linked' ? '外部资料' : '资料库原件' }}</p>
        <p v-if="folderPath" class="material-viewer__path">{{ folderPath }}</p>
      </div>
      <div class="material-viewer__actions">
        <button
          v-if="material.storage === 'linked' && !readOnly"
          type="button"
          class="button button--primary"
          @click="emit('importMaterial')"
        >收进资料库</button>
        <button
          v-if="material.type === 'image' && !failed"
          type="button"
          class="button"
          :aria-pressed="zoomed"
          @click="zoomed = !zoomed"
        >{{ zoomed ? '适应窗口' : '查看原尺寸' }}</button>
      </div>
    </header>

    <div class="material-viewer__meta">
      <span>{{ material.name }}</span>
      <span>{{ formatSize(material.byte_size) }}</span>
      <span v-if="material.source_name">{{ material.source_name }}</span>
      <span v-if="material.state === 'missing'" class="material-viewer__warning">原文件已不可用</span>
      <span v-else-if="material.state === 'detached'" class="material-viewer__warning">已停止监控，仍保留关联记录</span>
    </div>

    <div class="material-viewer__stage" :class="`material-viewer__stage--${material.type}`">
      <p v-if="loading && !failed" class="material-viewer__loading" role="status">正在读取原件…</p>
      <div v-if="failed || material.state === 'missing'" class="material-viewer__empty" role="alert">
        <NavIcon name="archive" />
        <strong>原件暂时无法读取</strong>
        <p v-if="material.storage === 'linked'">请确认外部目录仍可访问，或重新扫描资料源。</p>
        <p v-else>资料库中的原件可能已移动或损坏，可尝试从备份恢复。</p>
      </div>

      <img
        v-else-if="material.type === 'image'"
        :src="src"
        :alt="title || material.name"
        :class="{ 'is-zoomed': zoomed }"
        @load="ready"
        @error="unavailable"
      />
      <iframe
        v-else-if="material.type === 'pdf'"
        :src="src"
        :title="title || material.name"
        @load="ready"
        @error="unavailable"
      ></iframe>
      <video
        v-else-if="material.type === 'video'"
        :src="src"
        controls
        preload="metadata"
        @loadedmetadata="ready"
        @error="unavailable"
      ></video>
      <audio
        v-else-if="material.type === 'audio'"
        :src="src"
        controls
        preload="metadata"
        @loadedmetadata="ready"
        @error="unavailable"
      ></audio>
      <div v-else class="material-document">
        <pre v-if="extractedText">{{ extractedText }}</pre>
        <div v-else class="material-viewer__empty">
          <NavIcon name="note" />
          <strong>这份资料没有可提取的文字</strong>
          <p>原件已保存在知迹中，文件信息可用于打标签、整理和搜索。</p>
        </div>
      </div>
    </div>
  </section>
</template>

<style scoped>
.material-viewer { display: grid; min-height: 0; gap: 14px; }
.material-viewer__header { display: flex; align-items: end; justify-content: space-between; gap: 16px; }
.material-viewer__actions { display: flex; flex-wrap: wrap; justify-content: end; gap: 6px; }
.material-viewer__meta { display: flex; flex-wrap: wrap; gap: 5px 12px; color: var(--muted); font-size: 11px; }
.material-viewer__path { margin: 2px 0 0; color: var(--faint); font-size: 11px; }
.material-viewer__warning { color: var(--warm); font-weight: 650; }
.material-viewer__stage {
  position: relative;
  display: grid;
  min-height: min(62vh, 720px);
  overflow: auto;
  place-items: center;
  border: 1px solid var(--line);
  border-radius: 16px;
  background: color-mix(in srgb, var(--panel) 78%, transparent);
}
.material-viewer__stage--image { background: color-mix(in srgb, var(--bg) 74%, #111); }
.material-viewer__stage--audio { min-height: 220px; }
.material-viewer__stage img { display: block; max-width: 100%; max-height: min(68vh, 760px); object-fit: contain; }
.material-viewer__stage img.is-zoomed { max-width: none; max-height: none; }
.material-viewer__stage iframe { width: 100%; min-height: min(68vh, 760px); border: 0; background: #fff; }
.material-viewer__stage video { width: 100%; max-height: min(68vh, 760px); background: #111; }
.material-viewer__stage audio { width: min(680px, 90%); }
.material-viewer__loading { position: absolute; inset: 16px auto auto 18px; margin: 0; color: var(--muted); font-size: 11px; }
.material-viewer__empty { display: grid; max-width: 420px; justify-items: center; gap: 8px; padding: 36px 24px; text-align: center; color: var(--muted); }
.material-viewer__empty strong { color: var(--text); }
.material-viewer__empty p { margin: 0; line-height: 1.7; }
.material-viewer__empty :deep(svg) { width: 32px; height: 32px; color: var(--accent); }
.material-document { width: min(780px, 92%); margin: auto; padding: 28px 0; }
.material-viewer__stage--text,
.material-viewer__stage--word,
.material-viewer__stage--spreadsheet,
.material-viewer__stage--file {
  min-height: 0;
  place-items: start center;
}
.material-viewer__stage--text .material-document,
.material-viewer__stage--word .material-document,
.material-viewer__stage--spreadsheet .material-document,
.material-viewer__stage--file .material-document { margin: 0 auto; }
.material-document pre {
  margin: 0;
  white-space: pre-wrap;
  overflow-wrap: anywhere;
  color: var(--text);
  font: 15px/1.85 var(--serif);
}
@media (max-width: 700px) {
  .material-viewer__header { align-items: start; flex-direction: column; }
  .material-viewer__actions { justify-content: start; }
  .material-viewer__stage { min-height: 52vh; border-radius: 12px; }
  .material-viewer__stage iframe { min-height: 62vh; }
}
</style>
