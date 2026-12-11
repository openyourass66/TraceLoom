<script setup lang="ts">
import { computed, onBeforeUnmount, onMounted, ref } from 'vue'
import {
  getEntry,
  isWorkspaceError,
  memoryHistory,
  memoryNatureLabels,
  memoryRevision,
  restoreMemoryRevision,
  type Entry,
  type MemorySnapshot,
} from './workspace'

const props = defineProps<{ entryId: string; expectedVersion: number; canRestore: boolean }>()
const emit = defineEmits<{ close: []; restored: [entry: Entry] }>()
const dialog = ref<HTMLDialogElement | null>(null)
const current = ref<Entry | null>(null)
const versions = ref<Awaited<ReturnType<typeof memoryHistory>>>([])
const revision = ref<Awaited<ReturnType<typeof memoryRevision>> | null>(null)
const selected = ref<number | null>(null)
const loading = ref(false)
const restoring = ref(false)
const confirming = ref(false)
const error = ref('')
let request = 0

const canUseRevision = computed(() => props.canRestore && !loading.value && !restoring.value &&
  revision.value && revision.value.version !== versions.value[0]?.version)

const comparison = computed(() => {
  if (!current.value || !revision.value) return []
  const { memory, ...entry } = current.value
  if (!memory) return []
  const active: MemorySnapshot = { ...entry, nature: memory.nature, sources: memory.sources }
  return [
    { label: '所选版本', content: revision.value.snapshot, time: revision.value.saved_at },
    { label: '当前已保存版本', content: active, time: entry.updated_at },
  ]
})

function formatTime(value: string): string {
  return new Date(value).toLocaleString('zh-CN', { hour12: false })
}

async function selectVersion(version: number): Promise<void> {
  const ticket = ++request
  selected.value = version
  revision.value = null
  confirming.value = false
  error.value = ''
  loading.value = true
  try {
    const result = await memoryRevision(props.entryId, version)
    if (ticket === request) revision.value = result
  } catch {
    if (ticket === request) error.value = '无法读取所选版本，请重试。'
  } finally {
    if (ticket === request) loading.value = false
  }
}

async function load(): Promise<void> {
  const ticket = ++request
  loading.value = true
  error.value = ''
  try {
    const [entry, history] = await Promise.all([getEntry(props.entryId), memoryHistory(props.entryId)])
    if (ticket !== request) return
    current.value = entry
    versions.value = history
    const first = history[1] ?? history[0]
    if (first) await selectVersion(first.version)
  } catch {
    if (ticket === request) error.value = '无法读取记忆历史，请重试。'
  } finally {
    if (ticket === request) loading.value = false
  }
}

async function restore(): Promise<void> {
  if (!canUseRevision.value || !revision.value) return
  restoring.value = true
  error.value = ''
  try {
    const entry = await restoreMemoryRevision(props.entryId, revision.value.version, props.expectedVersion)
    emit('restored', entry)
  } catch (cause) {
    error.value = isWorkspaceError(cause, 'VERSION_CONFLICT')
      ? '记忆已在别处更新，请重新打开条目后再试。'
      : '恢复历史版本失败，请重试。'
  } finally {
    restoring.value = false
    confirming.value = false
  }
}

onMounted(() => {
  dialog.value?.showModal()
  void load()
})
onBeforeUnmount(() => { request += 1 })
</script>

<template>
  <Teleport to="body">
    <dialog
      ref="dialog"
      class="confirmation-dialog memory-history"
      aria-labelledby="memory-history-title"
      @close="emit('close')"
      @cancel="restoring && $event.preventDefault()"
    >
      <header class="dialog__header">
        <h2 id="memory-history-title">记忆历史</h2>
        <button type="button" class="button" :disabled="restoring" @click="dialog?.close()">关闭</button>
      </header>
      <div class="dialog__body">
        <p v-if="error" class="history-error" role="alert">{{ error }}</p>
        <button v-if="error && !current" type="button" class="button" @click="load">重试</button>
        <div v-if="versions.length" class="property-field">
          <label for="memory-history-version">要查看的版本</label>
          <select
            id="memory-history-version"
            :value="selected"
            :disabled="restoring"
            @change="selectVersion(Number(($event.target as HTMLSelectElement).value))"
          >
            <option v-for="item in versions" :key="item.version" :value="item.version">
              第 {{ item.version }} 版 · {{ formatTime(item.saved_at) }}
            </option>
          </select>
        </div>
        <p v-if="loading" role="status">正在读取历史…</p>
        <p v-else-if="!error && !versions.length">暂无历史版本。</p>
        <button v-if="error && current && !revision && selected !== null" type="button" class="button" @click="selectVersion(selected)">重试版本</button>
        <div v-if="comparison.length" class="history-comparison">
          <section v-for="side in comparison" :key="side.label" class="history-side">
            <h3>{{ side.label }}</h3>
            <small>{{ formatTime(side.time) }}</small>
            <p><strong>{{ side.content.title }}</strong></p>
            <p>{{ memoryNatureLabels[side.content.nature] }} · 事件日期 {{ side.content.event_date || '未填写' }}</p>
            <p v-if="side.content.category">分类 · {{ side.content.category }}</p>
            <p v-if="side.content.tags.length">标签 · {{ side.content.tags.join('、') }}</p>
            <pre class="history-text">{{ side.content.body }}</pre>
            <h4>来源</h4>
            <ul class="history-sources">
              <li v-for="source in side.content.sources" :key="source.entry_id">
                {{ source.title }} · 第 {{ source.version }} 版
                <span v-if="source.status === 'changed'"> · 原文已更新</span>
                <span v-if="source.status === 'unavailable'"> · 来源不可用</span>
                <pre v-if="source.excerpt" class="history-text">{{ source.excerpt }}</pre>
              </li>
            </ul>
          </section>
        </div>
      </div>
      <footer v-if="revision" class="confirmation-dialog__actions history-actions">
        <p v-if="!canRestore">当前可查看历史。编辑时请先处理未保存的修改。</p>
        <template v-else-if="confirming">
          <p role="status">将第 {{ revision.version }} 版保存为新的当前版本？</p>
          <button type="button" class="button" :disabled="restoring" @click="confirming = false">取消</button>
          <button type="button" class="button button--primary" :disabled="restoring" @click="restore">确认恢复</button>
        </template>
        <button v-else-if="canUseRevision" type="button" class="button button--primary" @click="confirming = true">恢复此版本…</button>
      </footer>
    </dialog>
  </Teleport>
</template>

<style scoped>
.memory-history { width: min(55rem, calc(100% - 2rem)); }
.memory-history .dialog__body { max-height: calc(85vh - 10rem); overflow: auto; }
.history-comparison { display: grid; grid-template-columns: repeat(2, minmax(0, 1fr)); gap: .8rem; }
.history-side { border: 1px solid var(--line); border-radius: 5px; padding: .75rem; overflow-wrap: anywhere; }
.history-side :is(h3, h4, p) { margin: 0 0 .45rem; }
.history-side small { display: block; color: var(--muted); margin: 0 0 .6rem; }
.history-text { background: var(--sidebar); padding: .6rem; max-height: 16rem; overflow: auto; white-space: pre-wrap; font: inherit; }
.history-sources { padding-inline-start: 1rem; }
.history-error { color: var(--error); }
.history-actions { flex-wrap: wrap; }
.history-actions p { margin: 0 auto 0 0; }
@media (max-width: 640px) { .history-comparison { grid-template-columns: minmax(0, 1fr); } }
</style>
