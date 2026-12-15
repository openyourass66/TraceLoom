<script setup lang="ts">
import { computed, nextTick, ref } from 'vue'
import MarkdownEditor from './MarkdownEditor.vue'
import MaterialViewer from './MaterialViewer.vue'
import NavIcon from './NavIcon.vue'
import type { RichFormatAction } from './RichTextEditor.vue'
import WorkspaceMenu from './WorkspaceMenu.vue'
import {
  entryDisplayTitle,
  type EntryKind,
  type EntrySummary,
  type MaterialDetails,
  type MaterialType,
  type MemoryNature,
  type MemoryType,
  type PrivacyLevel,
} from './workspace'

interface MenuItem {
  id: string
  label: string
  shortcut?: string
  disabled?: boolean
  danger?: boolean
  separatorBefore?: boolean
}

export interface EditableDraft {
  id: string | null
  kind: EntryKind
  title: string
  body: string
  eventDate: string
  tagsText: string
  annotation: string
  private: boolean
  privacyLevel: PrivacyLevel
  memoryType: MemoryType | ''
  nature: MemoryNature | ''
  locked: boolean
  createdAt: string | null
}

const props = defineProps<{
  documentKey: string
  draft: EditableDraft
  editorMode: 'source' | 'rich' | 'preview'
  isMaterialEntry: boolean
  currentMaterial: MaterialDetails | null
  materialText: string
  materialTextVisible: boolean
  currentFolderPath: string
  saveStateText: string
  saveStateTone: 'idle' | 'saving' | 'dirty' | 'saved' | 'conflict'
  propertiesOpen: boolean
  privacyFloorLabel: string
  isReady: boolean
  busy: boolean
  contentCommands: ReadonlyArray<MenuItem>
  moreCommands: ReadonlyArray<MenuItem>
  entryKindLabels: Record<EntryKind, string>
  materialTypeLabels: Record<MaterialType, string>
  memoryTypeLabels: Record<MemoryType, string>
  memoryNatureLabels: Record<MemoryNature, string>
  privacyLabels: Record<PrivacyLevel, string>
  autofocusBody?: boolean
  isTodayBlank?: boolean
  recentJournals?: ReadonlyArray<EntrySummary>
}>()

const emit = defineEmits<{
  'save': []
  'update:title': [string]
  'update:body': [string]
  'update:tagsText': [string]
  'update:materialTextVisible': [boolean]
  'update:editorMode': ['source' | 'rich' | 'preview']
  'openProperties': [focusDate?: boolean]
  'toggleProperties': []
  'askCurrent': []
  'contentCommand': [string]
  'moreCommand': [string]
  'importMaterial': []
  'openRecentJournal': [EntrySummary]
}>()

const titleInput = ref<HTMLTextAreaElement | null>(null)
const bodyEditor = ref<InstanceType<typeof MarkdownEditor> | null>(null)
const propertiesBtn = ref<HTMLButtonElement | null>(null)
const tagInputOpen = ref(false)
const tagInputValue = ref('')
const tagInputEl = ref<HTMLInputElement | null>(null)

const formatButtons: ReadonlyArray<{ action: RichFormatAction; icon: string; label: string }> = [
  { action: 'heading', icon: 'heading', label: '二级标题' },
  { action: 'bold', icon: 'bold', label: '加粗' },
  { action: 'italic', icon: 'italic', label: '斜体' },
  { action: 'code', icon: 'code', label: '行内代码' },
  { action: 'bullet', icon: 'list-bullet', label: '无序列表' },
  { action: 'ordered', icon: 'list-ordered', label: '有序列表' },
  { action: 'quote', icon: 'quote', label: '引用' },
]

const parsedTags = computed(() => {
  const seen = new Set<string>()
  const tags: string[] = []
  for (const raw of props.draft.tagsText.split(/[,，、\n]/)) {
    const clean = raw.trim().replace(/^#+/, '').trim()
    if (!clean || seen.has(clean)) continue
    seen.add(clean)
    tags.push(clean)
  }
  return tags
})

const editorPlaceholder = computed(() => {
  if (props.draft.kind === 'journal') return '写下此刻的想法、见闻或片刻…'
  if (props.draft.kind === 'memory') return '记录这条记忆的具体内容…'
  return '开始输入正文…'
})

function formatLocalDate(value: string): string {
  const date = new Date(value)
  if (Number.isNaN(date.getTime())) return value
  return new Intl.DateTimeFormat('zh-CN', { year: 'numeric', month: '2-digit', day: '2-digit' }).format(date)
}

function shortMonthDay(value: string): string {
  const date = new Date(value)
  if (Number.isNaN(date.getTime())) return value
  return new Intl.DateTimeFormat('zh-CN', { month: 'long', day: 'numeric' }).format(date)
}

function focusTitle(): void {
  titleInput.value?.focus()
}

function focusBody(): void {
  bodyEditor.value?.focus()
}

function focusPropertiesTrigger(): void {
  if (propertiesBtn.value) propertiesBtn.value.focus()
  else titleInput.value?.focus()
}

function focusBodyFromTitle(event: KeyboardEvent): void {
  if (event.isComposing) return
  event.preventDefault()
  if (props.editorMode === 'preview') emit('update:editorMode', 'rich')
  void nextTick(() => bodyEditor.value?.focus())
}

function applyFormat(action: RichFormatAction): void {
  bodyEditor.value?.format(action)
}

function openTagInput(): void {
  tagInputOpen.value = true
  void nextTick(() => tagInputEl.value?.focus())
}

function commitTagInput(closeAfter = false): void {
  const incoming = tagInputValue.value
    .split(/[,，、\n]/)
    .map(item => item.trim().replace(/^#+/, '').trim())
    .filter(Boolean)
  if (incoming.length) {
    const next = [...parsedTags.value]
    for (const tag of incoming) {
      if (!next.includes(tag)) next.push(tag)
    }
    emit('update:tagsText', next.join(', '))
  }
  tagInputValue.value = ''
  if (closeAfter) tagInputOpen.value = false
}

function removeTag(tag: string): void {
  const next = parsedTags.value.filter(item => item !== tag)
  emit('update:tagsText', next.join(', '))
}

function handleTagKeydown(event: KeyboardEvent): void {
  if (event.isComposing) return
  if (event.key === 'Enter' || event.key === ',' || event.key === '，') {
    event.preventDefault()
    if (!tagInputValue.value.trim()) {
      tagInputOpen.value = false
      return
    }
    commitTagInput(false)
  } else if (event.key === 'Escape') {
    event.preventDefault()
    tagInputValue.value = ''
    tagInputOpen.value = false
  }
}

defineExpose({
  focusTitle,
  focusBody,
  focusPropertiesTrigger,
})
</script>

<template>
  <form
    id="entry-form"
    :key="documentKey"
    class="document-sheet"
    :class="{ 'journal-page': draft.kind === 'journal' }"
    aria-label="编辑条目"
    @submit.prevent="emit('save')"
  >
    <svg v-if="draft.kind === 'journal'" class="journal-route-art" viewBox="0 0 280 150" aria-hidden="true">
      <path class="journal-route-art__route" d="M16 116c29-34 52-34 77-18 24 16 43 12 66-10 20-19 44-32 71-26 18 4 31 15 42 31" />
      <circle cx="16" cy="116" r="4" />
      <circle cx="94" cy="98" r="4" />
      <circle cx="160" cy="88" r="4" />
      <circle cx="272" cy="93" r="4" />
      <path d="M5 132c48-10 94-14 138-9 47 5 90 4 132-8" />
    </svg>

    <div class="document-meta">
      <span class="document-meta__kind">{{ isMaterialEntry && currentMaterial ? materialTypeLabels[currentMaterial.type] : entryKindLabels[draft.kind] }}</span>
      <span v-if="draft.kind === 'memory'">{{ draft.memoryType ? memoryTypeLabels[draft.memoryType] : '未标注类型' }}</span>
      <span v-if="draft.kind === 'memory' && draft.nature">{{ memoryNatureLabels[draft.nature] }}</span>
      <span v-if="draft.kind === 'memory' && draft.locked">已锁定</span>
      <button
        v-if="draft.eventDate"
        type="button"
        class="document-date"
        aria-label="更改事件日期"
        title="点击更改日期"
        @click="emit('openProperties', true)"
      >
        <NavIcon name="calendar" />
        <span>{{ draft.eventDate }}</span>
      </button>
      <span v-else-if="draft.createdAt">{{ formatLocalDate(draft.createdAt) }}</span>
      <span v-if="draft.private" class="document-private">
        <span class="symbol" aria-hidden="true">&#xE72E;</span>{{ privacyLabels[draft.privacyLevel === 'normal' ? 'local_only' : draft.privacyLevel] }}
      </span>
      <span v-if="privacyFloorLabel" class="document-floor" :title="`关联来源要求最低隐私等级：${privacyFloorLabel}`">
        来源保护：{{ privacyFloorLabel }}
      </span>
      <span
        v-if="saveStateText"
        class="document-save-pill"
        :class="`is-${saveStateTone}`"
        role="status"
        aria-live="polite"
      >
        {{ saveStateText }}
      </span>
    </div>

    <textarea
      id="entry-title"
      ref="titleInput"
      :value="draft.title"
      class="document-title"
      :class="{
        'document-title--material': isMaterialEntry,
        'document-title--optional': draft.kind === 'journal',
      }"
      rows="1"
      maxlength="300"
      autocomplete="off"
      spellcheck="false"
      :placeholder="draft.kind === 'journal' ? '标题（可选）' : '无标题'"
      aria-label="标题"
      @input="emit('update:title', ($event.target as HTMLTextAreaElement).value)"
      @keydown.enter="focusBodyFromTitle"
    ></textarea>

    <div class="document-tags" aria-label="条目标签">
      <span v-for="tag in parsedTags" :key="tag" class="document-tag-chip">
        <span>#{{ tag }}</span>
        <button
          type="button"
          class="document-tag-chip__remove"
          :aria-label="`移除标签 ${tag}`"
          @click="removeTag(tag)"
        >
          <NavIcon name="x" />
        </button>
      </span>
      <input
        v-if="tagInputOpen"
        ref="tagInputEl"
        v-model="tagInputValue"
        type="text"
        class="document-tag-input"
        maxlength="48"
        placeholder="输入标签，回车确认"
        aria-label="新增标签"
        @keydown="handleTagKeydown"
        @blur="commitTagInput(true)"
      />
      <button
        v-else
        type="button"
        class="document-tag-add"
        @click="openTagInput"
      >
        <NavIcon name="plus" />
        <span>添加标签</span>
      </button>
    </div>

    <div class="document-toolbar document-toolbar--sticky" aria-label="条目工具栏">
      <div class="document-toolbar__left">
        <div v-if="isMaterialEntry" class="document-modes" role="group" aria-label="资料显示方式">
          <button type="button" :aria-pressed="!materialTextVisible" @click="emit('update:materialTextVisible', false)">
            <NavIcon name="journal" />原件
          </button>
          <button v-if="materialText" type="button" :aria-pressed="materialTextVisible" @click="emit('update:materialTextVisible', true)">
            提取文本
          </button>
        </div>
        <div v-else-if="editorMode === 'source' && draft.kind !== 'memory'" class="source-mode-bar">
          <span class="source-mode-bar__label">Markdown 源码</span>
          <button type="button" class="command-button" @click="emit('update:editorMode', 'rich')">
            返回所见即所得
          </button>
        </div>
        <div v-else-if="draft.kind !== 'memory'" class="format-icon-bar" role="group" aria-label="格式工具">
          <button
            v-for="item in formatButtons"
            :key="item.action"
            type="button"
            class="format-icon-btn"
            :aria-label="item.label"
            :title="item.label"
            @mousedown.prevent
            @click="applyFormat(item.action)"
          >
            <NavIcon :name="item.icon" />
          </button>
        </div>
      </div>

      <div class="document-actions">
        <button
          type="button"
          class="command-button ask-context"
          :disabled="!isReady || busy"
          @click="emit('askCurrent')"
        >
          <NavIcon name="assistant" />问问知迹
        </button>
        <WorkspaceMenu
          v-if="contentCommands.length"
          class="document-actions__menu"
          label="整理"
          :items="contentCommands"
          @select="emit('contentCommand', $event)"
        />
        <button
          ref="propertiesBtn"
          type="button"
          class="command-button document-actions__props"
          :aria-pressed="propertiesOpen"
          aria-controls="entry-properties"
          title="属性、日期与隐私"
          @click="emit('toggleProperties')"
        >
          <NavIcon name="sliders" />属性
        </button>
        <WorkspaceMenu
          v-if="moreCommands.length"
          class="document-actions__menu"
          label="更多"
          :items="moreCommands"
          @select="emit('moreCommand', $event)"
        />
      </div>
    </div>

    <slot name="above-editor" />

    <MaterialViewer
      v-if="isMaterialEntry && currentMaterial && !materialTextVisible"
      :key="`material-${documentKey}`"
      :material="currentMaterial"
      :title="draft.title"
      :extracted-text="materialText"
      :folder-path="currentFolderPath"
      @import-material="emit('importMaterial')"
    />
    <MarkdownEditor
      v-else
      :key="documentKey"
      ref="bodyEditor"
      :model-value="draft.body"
      :mode="isMaterialEntry ? 'preview' : editorMode"
      :placeholder="editorPlaceholder"
      :autofocus="autofocusBody"
      @update:model-value="emit('update:body', $event)"
    />

    <section
      v-if="isTodayBlank && recentJournals && recentJournals.length"
      class="today-recent"
      aria-labelledby="today-recent-title"
    >
      <header class="today-recent__head">
        <h2 id="today-recent-title">最近几天</h2>
        <span>点击即可回顾</span>
      </header>
      <ul class="today-recent__list">
        <li v-for="item in recentJournals" :key="item.id">
          <button type="button" class="today-recent__row" @click="emit('openRecentJournal', item)">
            <span class="today-recent__date">{{ shortMonthDay(item.event_date || item.updated_at) }}</span>
            <span class="today-recent__title">{{ entryDisplayTitle(item) }}</span>
            <span v-if="item.tags.length" class="today-recent__tags">
              {{ item.tags.slice(0, 2).map(t => `#${t}`).join(' ') }}
            </span>
          </button>
        </li>
      </ul>
    </section>

    <slot name="below-editor" />
  </form>
</template>

<style scoped>
.document-date {
  display: inline-flex;
  align-items: center;
  gap: 4px;
}

.document-date :deep(svg) {
  width: 13px;
  height: 13px;
}

.document-save-pill {
  margin-left: auto;
  font-size: 11px;
  letter-spacing: 0.03em;
  color: var(--faint, var(--muted));
}

.document-save-pill.is-saving {
  color: var(--accent);
}

.document-save-pill.is-dirty {
  color: var(--warm);
}

.document-save-pill.is-conflict {
  color: var(--danger, #c43e3e);
  font-weight: 600;
}

.document-title--optional::placeholder {
  opacity: 0.42;
  font-weight: 400;
}

.document-tags {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 6px;
  margin: 4px 0 8px;
  min-height: 24px;
}

.document-tag-chip {
  display: inline-flex;
  align-items: center;
  gap: 3px;
  padding: 2px 7px;
  border-radius: 99px;
  background: color-mix(in srgb, var(--accent) 10%, transparent);
  color: var(--accent);
  font-size: 12px;
  line-height: 1.4;
}

.document-tag-chip__remove {
  display: inline-flex;
  align-items: center;
  justify-content: center;
  width: 16px;
  height: 16px;
  padding: 0;
  border: 0;
  border-radius: 50%;
  background: transparent;
  color: inherit;
  opacity: 0.7;
  cursor: pointer;
}

.document-tag-chip__remove:hover {
  opacity: 1;
  background: color-mix(in srgb, var(--accent) 16%, transparent);
}

.document-tag-chip__remove :deep(svg) {
  width: 11px;
  height: 11px;
}

.document-tag-add {
  display: inline-flex;
  align-items: center;
  gap: 3px;
  padding: 2px 8px;
  border: 1px dashed color-mix(in srgb, var(--line) 90%, transparent);
  border-radius: 99px;
  background: transparent;
  color: var(--muted);
  font-size: 12px;
  cursor: pointer;
}

.document-tag-add:hover {
  border-color: var(--accent);
  color: var(--accent);
}

.document-tag-add :deep(svg) {
  width: 12px;
  height: 12px;
}

.document-tag-input {
  width: 132px;
  height: 24px;
  padding: 0 8px;
  border: 1px solid var(--accent);
  border-radius: 99px;
  background: var(--paper, var(--surface));
  color: var(--text);
  font-size: 12px;
  outline: none;
}

.document-toolbar--sticky {
  position: sticky;
  top: 0;
  z-index: 10;
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 8px;
  min-height: 40px;
  max-height: none;
  overflow: visible;
  margin: 0 -10px 14px;
  padding: 5px 10px;
  border-top: 1px solid color-mix(in srgb, var(--line) 75%, transparent);
  border-bottom: 1px solid color-mix(in srgb, var(--line) 90%, transparent);
  background: color-mix(in srgb, var(--paper, var(--surface)) 93%, transparent);
  backdrop-filter: blur(8px);
}

.document-toolbar__left {
  display: flex;
  align-items: center;
  min-width: 0;
}

.format-icon-bar {
  display: inline-flex;
  align-items: center;
  gap: 2px;
}

.format-icon-btn {
  display: inline-flex;
  align-items: center;
  justify-content: center;
  width: 28px;
  height: 28px;
  padding: 0;
  border: 0;
  border-radius: 6px;
  background: transparent;
  color: var(--muted);
  cursor: pointer;
}

.format-icon-btn:hover {
  background: var(--hover);
  color: var(--text);
}

.format-icon-btn :deep(svg) {
  width: 15px;
  height: 15px;
}

.source-mode-bar {
  display: inline-flex;
  align-items: center;
  gap: 8px;
}

.source-mode-bar__label {
  font-size: 12px;
  color: var(--warm);
  font-weight: 500;
}

.document-actions__props {
  display: inline-flex;
  align-items: center;
  gap: 4px;
  height: 30px;
  min-height: 30px;
  padding-inline: 8px;
  border-radius: 7px;
  font-size: 11px;
  color: var(--muted);
}

.document-actions__props[aria-pressed="true"] {
  background: var(--active);
  color: var(--accent);
}

.document-actions__props :deep(svg) {
  width: 13px;
  height: 13px;
}

.today-recent {
  margin-top: 28px;
  padding-top: 16px;
  border-top: 1px dashed color-mix(in srgb, var(--line) 85%, transparent);
}

.today-recent__head {
  display: flex;
  align-items: baseline;
  justify-content: space-between;
  margin-bottom: 10px;
}

.today-recent__head h2 {
  margin: 0;
  font: 500 13px/1.4 var(--sans);
  color: var(--muted);
}

.today-recent__head span {
  font-size: 11px;
  color: var(--faint, var(--muted));
}

.today-recent__list {
  list-style: none;
  margin: 0;
  padding: 0;
  display: grid;
  gap: 6px;
}

.today-recent__row {
  display: flex;
  align-items: center;
  gap: 12px;
  width: 100%;
  padding: 8px 10px;
  border: 1px solid color-mix(in srgb, var(--line) 70%, transparent);
  border-radius: 8px;
  background: color-mix(in srgb, var(--paper, var(--surface)) 70%, transparent);
  color: var(--text);
  text-align: left;
  cursor: pointer;
}

.today-recent__row:hover {
  border-color: color-mix(in srgb, var(--accent) 40%, var(--line));
  background: var(--hover);
}

.today-recent__date {
  flex: none;
  font-size: 12px;
  color: var(--warm);
  font-variant-numeric: tabular-nums;
  min-width: 58px;
}

.today-recent__title {
  flex: 1;
  min-width: 0;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
  font-size: 13px;
}

.today-recent__tags {
  flex: none;
  font-size: 11px;
  color: var(--muted);
}
</style>
