<script setup lang="ts">
import { computed, nextTick, ref } from 'vue'
import { getEntry, type Entry, type EntrySummary, type MemorySource } from './workspace'

const sources = defineModel<MemorySource[]>({ required: true })
const props = defineProps<{ entries: EntrySummary[]; disabled?: boolean; single?: boolean }>()
const emit = defineEmits<{ openSource: [id: string] }>()

const dialog = ref<HTMLDialogElement | null>(null)
const addButton = ref<HTMLButtonElement | null>(null)
const filter = ref('')
const selected = ref<Entry | null>(null)
const sourceText = ref<HTMLElement | null>(null)
const loading = ref(false)
const error = ref('')
let request = 0

function focusAdd(): void {
  addButton.value?.focus()
}

defineExpose({ focusAdd })

const options = computed(() => {
  const term = filter.value.normalize('NFKC').toLowerCase().trim()
  return props.entries.filter((entry) =>
    entry.kind !== 'memory' && entry.title.normalize('NFKC').toLowerCase().includes(term),
  ).slice(0, 100)
})

async function selectSource(id: string): Promise<void> {
  const ticket = ++request
  selected.value = null
  error.value = ''
  loading.value = Boolean(id)
  if (!id) return
  try {
    const entry = await getEntry(id)
    if (ticket !== request) return
    if (entry.deleted_at || entry.kind === 'memory') {
      error.value = '这条来源已不可用。'
      return
    }
    selected.value = entry
  } catch {
    if (ticket === request) error.value = '来源载入失败，请重新选择。'
  } finally {
    if (ticket === request) loading.value = false
  }
}

function openChooser(id = ''): void {
  filter.value = ''
  void selectSource(id)
  dialog.value?.showModal()
}

function closeChooser(): void {
  request += 1
  loading.value = false
  selected.value = null
}

function addSource(fragment: boolean): void {
  const entry = selected.value
  if (!entry) return
  let start: number | null = null
  let end: number | null = null
  let excerpt: string | null = null
  if (fragment) {
    const selection = window.getSelection()
    const root = sourceText.value
    const range = selection?.rangeCount ? selection.getRangeAt(0) : null
    if (!range || range.collapsed || !root?.contains(range.commonAncestorContainer)) {
      error.value = '请先选中一段原文。'
      return
    }
    const prefix = range.cloneRange()
    prefix.selectNodeContents(root)
    prefix.setEnd(range.startContainer, range.startOffset)
    excerpt = range.toString()
    start = Array.from(prefix.toString()).length
    end = start + Array.from(excerpt).length
    if (end - start > 20000) {
      error.value = '片段最多可包含 20,000 个字符。'
      return
    }
  }
  const source: MemorySource = {
    entry_id: entry.id, version: entry.version, start, end, excerpt,
    title: entry.title, current_version: entry.version, status: 'current',
  }
  const index = sources.value.findIndex((value) => value.entry_id === source.entry_id)
  if (index < 0 && sources.value.length >= 50) {
    error.value = '一条记忆最多关联 50 条来源。'
    return
  }
  sources.value = props.single ? [source] : index < 0
    ? [...sources.value, source]
    : sources.value.map((value, i) => i === index ? source : value)
  dialog.value?.close()
}

function filterSources(): void {
  const current = selected.value
  if (current) {
    void nextTick(() => {
      if (!options.value.some((entry) => entry.id === current.id)) {
        void selectSource('')
      }
    })
  }
}
</script>

<template>
  <section
    class="memory-sources"
    :class="{ 'memory-sources--document': !single }"
    :aria-label="single ? '关系来源' : '记忆来源'"
  >
    <div class="memory-source-heading">
      <strong>来源</strong>
      <button ref="addButton" type="button" class="button" :disabled="disabled" @click="openChooser()">{{ single && sources.length ? '更换来源' : '添加来源' }}</button>
    </div>
    <p v-if="!sources.length && !single" class="memory-source-hint">保存前请添加至少一条来源。</p>
    <ul v-else class="memory-source-list" :tabindex="!single && sources.length > 1 ? 0 : undefined">
      <li v-for="source in sources" :key="source.entry_id">
        <strong>{{ source.title }}</strong>
        <span class="memory-source-hint">来源版本 {{ source.version }}</span>
        <p v-if="source.status === 'changed'" class="memory-source-warning">原文已更新，请重新核对</p>
        <p v-if="source.status === 'unavailable'" class="memory-source-warning">来源不可用</p>
        <pre v-if="source.excerpt" class="memory-source-excerpt">{{ source.excerpt }}</pre>
        <div class="memory-source-actions">
          <button v-if="source.status !== 'unavailable'" type="button" class="button" @click="emit('openSource', source.entry_id)">
            {{ source.status === 'changed' ? '打开现行原文' : '打开原文' }}
          </button>
          <button v-if="source.status === 'changed'" type="button" class="button" :disabled="disabled" @click="openChooser(source.entry_id)">核对</button>
          <button type="button" class="button" :disabled="disabled" @click="sources = sources.filter((item) => item.entry_id !== source.entry_id)">移除</button>
        </div>
      </li>
    </ul>
  </section>

  <Teleport to="body">
    <dialog ref="dialog" class="confirmation-dialog memory-source-dialog" :aria-label="single ? '选择关系来源' : '选择记忆来源'" @close="closeChooser">
      <header class="dialog__header">
        <h2>{{ single ? '选择关系来源' : '选择记忆来源' }}</h2>
        <button type="button" class="button" @click="dialog?.close()">关闭</button>
      </header>
      <div class="dialog__body">
        <div class="property-field">
          <label :for="single ? 'relation-source-filter' : 'memory-source-filter'">按标题筛选</label>
          <input :id="single ? 'relation-source-filter' : 'memory-source-filter'" v-model="filter" type="search" @input="filterSources" />
        </div>
        <div class="property-field">
          <label :for="single ? 'relation-source-entry' : 'memory-source-entry'">笔记或日记</label>
          <select :id="single ? 'relation-source-entry' : 'memory-source-entry'" :value="selected?.id ?? ''" @change="selectSource(($event.target as HTMLSelectElement).value)">
            <option value="">请选择来源</option>
            <option v-for="entry in options" :key="entry.id" :value="entry.id">{{ entry.title }}</option>
          </select>
        </div>
        <p v-if="loading" role="status">正在读取原文…</p>
        <p v-if="error" class="memory-source-warning" role="alert">{{ error }}</p>
        <pre v-if="selected" ref="sourceText" tabindex="0" aria-label="可选中的来源原文" class="memory-source-preview">{{ selected.body }}</pre>
      </div>
      <footer class="confirmation-dialog__actions">
        <button type="button" class="button" :disabled="!selected" @mousedown.prevent @click="addSource(true)">引用选中文段</button>
        <button type="button" class="button button--primary" :disabled="!selected" @click="addSource(false)">引用整条</button>
      </footer>
    </dialog>
  </Teleport>
</template>

<style scoped>
.memory-sources { margin-top: 1rem; }
.memory-source-heading, .memory-source-actions { display: flex; flex-wrap: wrap; gap: .4rem; align-items: center; }
.memory-source-heading { justify-content: space-between; }
.memory-source-list { list-style: none; margin: .5rem 0 0; padding: 0; }
.memory-sources--document .memory-source-list {
  max-height: min(12rem, 32dvh);
  overflow-y: auto;
  scrollbar-gutter: stable;
}
.memory-source-list li { padding: .55rem 0; border-top: 1px solid var(--line); overflow-wrap: anywhere; }
.memory-source-hint { display: block; color: var(--muted); font-size: .82rem; }
.memory-source-warning { color: var(--error); margin: .3rem 0; }
.memory-source-excerpt, .memory-source-preview { white-space: pre-wrap; overflow-wrap: anywhere; font: inherit; overflow: auto; }
.memory-source-excerpt { max-height: 7rem; }
.memory-source-preview { max-height: 32vh; padding: .65rem; border: 1px solid var(--line); user-select: text; }
.memory-source-dialog { width: min(40rem, calc(100% - 2rem)); }
.memory-source-dialog .confirmation-dialog__actions { flex-wrap: wrap; }
</style>
