<script setup lang="ts">
import { nextTick, onMounted, ref, watch } from 'vue'
import NavIcon from './NavIcon.vue'
import {
  isWorkspaceError,
  listKnowledgeSources,
  scanKnowledgeSource,
  startKnowledgeSource,
  toggleKnowledgeSource,
  type KnowledgeSource,
} from './workspace'

const props = defineProps<{ open: boolean }>()
const emit = defineEmits<{ close: []; changed: [] }>()
const dialog = ref<HTMLDialogElement | null>(null)
const sources = ref<KnowledgeSource[]>([])
const busyId = ref('')
const error = ref('')
const recursive = ref(true)
const indexText = ref(true)
let disposed = false

function failureText(cause: unknown): string {
  if (isWorkspaceError(cause, 'CANCELLED')) return ''
  if (isWorkspaceError(cause, 'SOURCE_PATH_INVALID')) {
    return '请选择资料库之外、当前账户可读取的文件夹。'
  }
  if (isWorkspaceError(cause, 'SOURCE_TOO_MANY')) {
    return '这个目录包含超过 5000 个支持文件，请选择较小的目录。'
  }
  return '无法更新资料源，请检查目录权限后重试。'
}

async function refresh(): Promise<void> {
  try {
    sources.value = await listKnowledgeSources()
    if (!disposed) error.value = ''
  } catch (cause) {
    if (!disposed) error.value = failureText(cause)
  }
}

async function start(): Promise<void> {
  if (busyId.value) return
  busyId.value = 'start'
  error.value = ''
  try {
    await startKnowledgeSource({ recursive: recursive.value, index_text: indexText.value })
    await refresh()
    emit('changed')
  } catch (cause) {
    if (!disposed) error.value = failureText(cause)
  } finally {
    busyId.value = ''
  }
}

async function scan(source: KnowledgeSource): Promise<void> {
  if (busyId.value) return
  busyId.value = source.id
  error.value = ''
  try {
    await scanKnowledgeSource(source.id)
    await refresh()
    emit('changed')
  } catch (cause) {
    if (!disposed) error.value = failureText(cause)
  } finally {
    busyId.value = ''
  }
}

async function toggle(source: KnowledgeSource): Promise<void> {
  if (busyId.value) return
  busyId.value = source.id
  error.value = ''
  try {
    await toggleKnowledgeSource(source.id, !source.enabled)
    await refresh()
    emit('changed')
  } catch (cause) {
    if (!disposed) error.value = failureText(cause)
  } finally {
    busyId.value = ''
  }
}

function statusText(source: KnowledgeSource): string {
  if (!source.enabled) return '已暂停'
  if (source.last_error === 'too_many') return '文件超过 5000 个'
  if (source.last_error) return '目录不可用'
  return source.last_scan_at ? '正在监控' : '等待首次扫描'
}

watch(() => props.open, async open => {
  if (!open) return
  await nextTick()
  dialog.value?.showModal()
  void refresh()
}, { immediate: true })

onMounted(() => { void refresh() })
</script>

<template>
  <Teleport to="body">
    <dialog
      v-if="open"
      ref="dialog"
      class="confirmation-dialog knowledge-sources-dialog"
      aria-labelledby="sources-title"
      @close="emit('close')"
    >
      <header class="dialog__header">
        <div>
          <p class="kicker">Sources</p>
          <h2 id="sources-title">资料源</h2>
        </div>
        <button type="button" class="button" @click="dialog?.close()">关闭</button>
      </header>
      <div class="dialog__body source-dialog-body">
        <p v-if="error" role="alert">{{ error }}</p>
        <section class="source-start">
          <div>
            <strong>关联已有目录</strong>
            <p>文件继续留在原位置。关闭监控不会删除知识库中的资料条目或已提取文字。</p>
          </div>
          <label><input v-model="recursive" type="checkbox" /> 包含子目录</label>
          <label><input v-model="indexText" type="checkbox" /> 建立文本索引</label>
          <button type="button" class="button button--primary" :disabled="Boolean(busyId)" @click="start">
            <NavIcon name="folder" />{{ busyId === 'start' ? '正在扫描…' : '选择文件夹' }}
          </button>
        </section>

        <section v-if="sources.length" class="source-list" aria-label="已关联资料源">
          <article v-for="source in sources" :key="source.id" class="source-row">
            <div class="source-row__main">
              <span class="source-row__glyph"><NavIcon name="folder" /></span>
              <div>
                <strong>{{ source.name }}</strong>
                <p>{{ source.path }}</p>
                <small>{{ statusText(source) }} · {{ source.item_count }} 个关联文件</small>
              </div>
            </div>
            <div class="source-row__actions">
              <button type="button" class="button" :disabled="Boolean(busyId) || !source.enabled" @click="scan(source)">立即扫描</button>
              <button type="button" class="button" :disabled="Boolean(busyId)" @click="toggle(source)">
                {{ source.enabled ? '暂停' : '继续' }}
              </button>
            </div>
          </article>
        </section>
        <p v-else class="source-empty">还没有关联目录。关联后，已有文件会直接出现在知识库列表中。</p>

        <p class="source-footnote">外部资料不会复制进完整备份，也不受加密资料库保护。需要统一备份时，可在资料查看器中选择“收进资料库”。</p>
      </div>
    </dialog>
  </Teleport>
</template>

<style scoped>
.knowledge-sources-dialog { width: min(820px, calc(100vw - 32px)); }
.source-dialog-body { display: grid; gap: 14px; }
.source-start {
  display: grid;
  grid-template-columns: minmax(0, 1fr) auto auto;
  align-items: center;
  gap: 10px 14px;
  padding: 14px;
  border: 1px solid var(--line);
  border-radius: 12px;
  background: color-mix(in srgb, var(--paper) 78%, transparent);
}
.source-start > div { grid-column: 1 / -1; }
.source-start strong { display: block; margin-bottom: 4px; }
.source-start p, .source-empty, .source-footnote { margin: 0; color: var(--muted); font-size: 11px; line-height: 1.7; }
.source-start label { display: flex; align-items: center; gap: 5px; font-size: 11px; white-space: nowrap; }
.source-list { display: grid; gap: 7px; }
.source-row {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 12px;
  padding: 10px 0;
  border-bottom: 1px solid var(--line);
}
.source-row__main { display: flex; min-width: 0; align-items: center; gap: 10px; }
.source-row__glyph { display: grid; width: 34px; height: 34px; flex: 0 0 auto; place-items: center; border-radius: 9px; background: var(--active); color: var(--accent); }
.source-row__main div { min-width: 0; }
.source-row strong { display: block; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
.source-row p { margin: 2px 0; overflow: hidden; color: var(--muted); font-size: 11px; text-overflow: ellipsis; white-space: nowrap; }
.source-row small { color: var(--faint); font-size: 11px; }
.source-row__actions { display: flex; flex: 0 0 auto; flex-wrap: wrap; gap: 5px; }
@media (max-width: 620px) {
  .source-start { grid-template-columns: 1fr; }
  .source-row { align-items: start; flex-direction: column; }
}
</style>
