<script setup lang="ts">
import { computed, nextTick, onBeforeUnmount, onMounted, ref, watch } from 'vue'
import NavIcon from './NavIcon.vue'
import { useEntrySearch } from './useEntrySearch'
import { entryDisplayTitle, type EntrySearchResult, type OrganizationView } from './workspace'

const props = defineProps<{
  ready: boolean
  disabled?: boolean
}>()

const emit = defineEmits<{
  open: [entry: EntrySearchResult]
  search: [query: string]
  ask: [query: string]
}>()

const root = ref<HTMLElement | null>(null)
const input = ref<HTMLInputElement | null>(null)
const open = ref(false)
const selectedIndex = ref(-1)
const kind = ref<'all'>('all')
const organization = ref<OrganizationView>('active')
const category = ref('')
const memoryType = ref<''>('')

const {
  text,
  entries,
  busy,
  error,
} = useEntrySearch(
  () => open.value,
  () => props.ready,
  kind,
  organization,
  category,
  memoryType,
)

const query = computed(() => text.value.trim())
const results = computed(() => entries.value.slice(0, 7))
const groups = computed(() => {
  const labels = { journal: '日记', note: '知识库', memory: '记忆' }
  return (['journal', 'note', 'memory'] as const)
    .map(type => ({
      type,
      label: labels[type],
      items: results.value.filter(entry => entry.kind === type),
    }))
    .filter(group => group.items.length)
})
const activeId = computed(() =>
  selectedIndex.value >= 0 ? `global-search-option-${results.value[selectedIndex.value]?.id}` : undefined,
)

function focusSearch() {
  if (props.disabled) return
  open.value = true
  void nextTick(() => input.value?.focus())
}

function closeSearch(blur = false) {
  open.value = false
  selectedIndex.value = -1
  if (blur) input.value?.blur()
}

// 搜索状态只属于顶栏：切换模块、打开结果和退出搜索都要真正清空查询，
// 避免列表已经不受查询控制、输入框却还留着旧关键词。
function clearSearch(blur = false) {
  text.value = ''
  selectedIndex.value = -1
  closeSearch(blur)
}

function selectEntry(entry: EntrySearchResult) {
  emit('open', entry)
  clearSearch(true)
}

function searchAll() {
  if (!query.value) return
  const value = query.value
  clearSearch(true)
  emit('search', value)
}

function ask() {
  const value = query.value
  clearSearch(true)
  emit('ask', value)
}

function handleKeydown(event: KeyboardEvent) {
  if (event.isComposing || event.keyCode === 229) return
  if (event.key === 'Escape') {
    event.preventDefault()
    // 第一次退出结果浮层，第二次清空查询。
    if (open.value) closeSearch(true)
    else clearSearch(true)
    return
  }
  if (event.ctrlKey && event.key === 'Enter') {
    event.preventDefault()
    ask()
    return
  }
  if (event.key === 'ArrowDown') {
    if (!results.value.length) return
    event.preventDefault()
    open.value = true
    selectedIndex.value = (selectedIndex.value + 1) % results.value.length
    return
  }
  if (event.key === 'ArrowUp') {
    if (!results.value.length) return
    event.preventDefault()
    selectedIndex.value = selectedIndex.value <= 0 ? results.value.length - 1 : selectedIndex.value - 1
    return
  }
  if (event.key === 'Enter') {
    event.preventDefault()
    const selected = results.value[selectedIndex.value]
    if (selected) selectEntry(selected)
    else searchAll()
  }
}

function handleDocumentPointer(event: PointerEvent) {
  if (!open.value || root.value?.contains(event.target as Node)) return
  closeSearch()
}

function handleGlobalShortcut(event: KeyboardEvent) {
  if (
    event.defaultPrevented
    || event.isComposing
    || props.disabled
    || document.querySelector('dialog:modal')
    || !event.ctrlKey
    || event.altKey
    || event.metaKey
    || event.shiftKey
    || event.key.toLowerCase() !== 'k'
  ) return
  event.preventDefault()
  event.stopPropagation()
  focusSearch()
}

function formatDate(value: string): string {
  const date = new Date(value)
  if (Number.isNaN(date.getTime())) return ''
  return date.toLocaleDateString('zh-CN', { month: 'short', day: 'numeric' })
}

watch(query, () => {
  selectedIndex.value = -1
  if (query.value) open.value = true
})

watch(results, () => {
  if (selectedIndex.value >= results.value.length) selectedIndex.value = results.value.length - 1
})

defineExpose({ clearSearch })

onMounted(() => {
  document.addEventListener('pointerdown', handleDocumentPointer)
  window.addEventListener('keydown', handleGlobalShortcut, true)
})

onBeforeUnmount(() => {
  document.removeEventListener('pointerdown', handleDocumentPointer)
  window.removeEventListener('keydown', handleGlobalShortcut, true)
})
</script>

<template>
  <div ref="root" class="global-search" :class="{ 'global-search--open': open }">
    <div class="global-search__field">
      <NavIcon name="search" />
      <input
        ref="input"
        v-model="text"
        type="search"
        maxlength="256"
        autocomplete="off"
        role="combobox"
        aria-label="全局搜索"
        aria-autocomplete="list"
        :aria-expanded="open"
        aria-controls="global-search-results"
        :aria-activedescendant="activeId"
        placeholder="搜索日记和资料，或直接问知迹"
        :disabled="disabled"
        @focus="open = true"
        @keydown="handleKeydown"
      />
      <kbd>Ctrl K</kbd>
      <button
        type="button"
        class="global-search__ask"
        :disabled="disabled"
        :title="query ? '把当前输入带入问问知迹' : '打开问问知迹'"
        @click="ask"
      >
        <NavIcon name="assistant" />
        <span>问知迹</span>
      </button>
    </div>

    <section v-if="open" id="global-search-results" class="global-search__panel" aria-live="polite">
      <template v-if="query">
        <div class="global-search__status">
          <span>{{ busy ? '正在本机搜索…' : '本地搜索，不会外发' }}</span>
          <button type="button" @click="searchAll">查看全部结果</button>
        </div>

        <p v-if="error" class="global-search__empty" role="alert">
          搜索失败。<button type="button" @click="searchAll">在资料库中重试</button>
        </p>
        <div v-else-if="groups.length" id="global-search-options" role="listbox" aria-label="搜索结果">
          <section v-for="group in groups" :key="group.type" class="global-search__group">
            <h2>{{ group.label }}</h2>
            <button
              v-for="entry in group.items"
              :id="`global-search-option-${entry.id}`"
              :key="entry.id"
              type="button"
              role="option"
              :aria-selected="results.indexOf(entry) === selectedIndex"
              :class="{ 'is-selected': results.indexOf(entry) === selectedIndex }"
              @click="selectEntry(entry)"
              @mouseenter="selectedIndex = results.indexOf(entry)"
            >
              <span class="global-search__entry-icon"><NavIcon :name="entry.kind" /></span>
              <span class="global-search__entry-copy">
                <strong>{{ entryDisplayTitle(entry) }}</strong>
                <small>{{ entry.snippet || entry.category || formatDate(entry.updated_at) }}</small>
              </span>
              <time v-if="entry.event_date || entry.updated_at">{{ formatDate(entry.event_date || entry.updated_at) }}</time>
            </button>
          </section>
        </div>
        <div v-else-if="!busy" class="global-search__empty">
          <p>没有找到本地记录。</p>
          <button type="button" @click="ask">用这个问题问问知迹</button>
        </div>
      </template>

      <div v-else class="global-search__hint">
        <p>输入关键词搜索日记、资料和记忆。</p>
        <p>点击「问知迹」或按 <kbd>Ctrl</kbd> + <kbd>Enter</kbd> 打开问答面板；有输入时会带入当前问题。</p>
      </div>
    </section>
  </div>
</template>

<style scoped>
.global-search {
  position: relative;
  width: min(100%, 620px);
  min-width: 0;
  justify-self: center;
}

.global-search__field {
  display: flex;
  min-height: 40px;
  align-items: center;
  gap: 8px;
  padding: 3px 4px 3px 12px;
  border: 1px solid var(--line-strong);
  border-radius: 10px;
  background: var(--paper);
  color: var(--muted);
}

.global-search__field:focus-within {
  border-color: color-mix(in srgb, var(--accent) 48%, var(--line));
  box-shadow: 0 0 0 2px color-mix(in srgb, var(--accent) 12%, transparent);
}

.global-search input {
  min-width: 0;
  flex: 1;
  padding: 5px 0;
  border: 0;
  outline: 0;
  background: transparent;
  color: var(--text);
  font-size: 13px;
}

.global-search input::placeholder { color: var(--muted); }
.global-search input::-webkit-search-cancel-button { appearance: none; }

.global-search__ask {
  display: inline-flex;
  min-height: 30px;
  flex: none;
  align-items: center;
  gap: 5px;
  padding: 4px 8px;
  border: 0;
  border-radius: 7px;
  background: var(--active);
  color: var(--accent);
  font-size: 11px;
  font-weight: 650;
}

.global-search__ask:hover:not(:disabled) {
  background: color-mix(in srgb, var(--accent) 14%, var(--paper));
}

.global-search__panel {
  position: absolute;
  z-index: 70;
  top: calc(100% + 8px);
  left: 0;
  width: 100%;
  max-height: min(520px, calc(100dvh - var(--topbar) - 32px));
  overflow: auto;
  padding: 8px;
  border: 1px solid var(--line);
  border-radius: 12px;
  background: var(--paper);
  box-shadow: 0 18px 48px color-mix(in srgb, var(--text) 18%, transparent);
}

.global-search__status {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 12px;
  padding: 3px 5px 8px;
  color: var(--faint);
  font-size: 11px;
}

.global-search__status button,
.global-search__empty button {
  padding: 2px 0;
  border: 0;
  background: transparent;
  color: var(--accent);
}

.global-search__group + .global-search__group {
  margin-top: 4px;
  padding-top: 6px;
  border-top: 1px solid var(--line);
}

.global-search__group h2 {
  margin: 0;
  padding: 4px 7px;
  color: var(--faint);
  font-size: 11px;
  font-weight: 700;
  letter-spacing: .12em;
}

.global-search__group > button {
  display: grid;
  width: 100%;
  grid-template-columns: 28px minmax(0, 1fr) auto;
  align-items: center;
  gap: 9px;
  padding: 8px 9px;
  border: 1px solid transparent;
  border-radius: 8px;
  background: transparent;
  color: var(--text);
  text-align: left;
}

.global-search__group > button:hover,
.global-search__group > button.is-selected {
  border-color: color-mix(in srgb, var(--accent) 18%, var(--line));
  background: var(--active);
}

.global-search__entry-icon {
  display: grid;
  width: 28px;
  height: 28px;
  place-items: center;
  border-radius: 7px;
  background: var(--panel);
  color: var(--accent);
}

.global-search__entry-copy {
  display: grid;
  min-width: 0;
  gap: 2px;
}

.global-search__entry-copy strong,
.global-search__entry-copy small {
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.global-search__entry-copy strong { font-size: 12px; font-weight: 650; }
.global-search__entry-copy small { color: var(--muted); font-size: 11px; }
.global-search__group time { color: var(--faint); font-size: 11px; white-space: nowrap; }

.global-search__hint,
.global-search__empty {
  padding: 12px;
  color: var(--muted);
  font-size: 12px;
  line-height: 1.6;
}

.global-search__hint p,
.global-search__empty p { margin: 0; }
.global-search__hint p + p { margin-top: 5px; }

kbd {
  padding: 1px 4px;
  border: 1px solid var(--line);
  border-radius: 4px;
  background: var(--panel);
  color: var(--faint);
  font: 11px/1.4 "Segoe UI Variable Text", "Microsoft YaHei UI", sans-serif;
}

@media (max-width: 880px) {
  .global-search__field > kbd { display: none; }
  .global-search__ask span { display: none; }
  .global-search__ask { width: 30px; justify-content: center; padding-inline: 0; }
}

@media (max-width: 520px) {
  .global-search {
    width: 36px;
  }

  .global-search__field {
    min-height: 34px;
    justify-content: center;
    padding: 0;
    overflow: hidden;
    border-color: transparent;
    background: transparent;
  }

  .global-search input {
    position: absolute;
    width: 1px;
    height: 1px;
    opacity: 0;
    pointer-events: none;
  }

  .global-search__ask { display: none; }
  .global-search--open .global-search__ask {
    display: inline-flex;
    width: 30px;
    justify-content: center;
    padding-inline: 0;
  }

  .global-search--open {
    position: fixed;
    z-index: 90;
    inset: 6px 6px auto;
    width: auto;
  }

  .global-search--open .global-search__field {
    justify-content: flex-start;
    padding: 3px 40px 3px 11px;
    border-color: var(--line-strong);
    background: var(--paper);
    box-shadow: 0 8px 28px color-mix(in srgb, var(--text) 18%, transparent);
  }

  .global-search--open input {
    position: static;
    width: auto;
    height: auto;
    flex: 1;
    opacity: 1;
    pointer-events: auto;
  }

  .global-search__panel {
    max-height: calc(100dvh - 58px);
  }
}
</style>
