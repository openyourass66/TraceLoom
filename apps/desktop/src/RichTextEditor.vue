<script setup lang="ts">
import { computed, onBeforeUnmount, onMounted, ref, watch } from 'vue'
import { defaultValueCtx, Editor, editorViewCtx, preserveSourceCtx, rootAttrsCtx, rootCtx } from '@milkdown/kit/core'
import { history } from '@milkdown/kit/plugin/history'
import { listener, listenerConfigCtx, listenerCtx } from '@milkdown/kit/plugin/listener'
import {
  commonmark,
  imageSchema,
  toggleBlockquoteCommand,
  toggleBulletListCommand,
  toggleEmphasisCommand,
  toggleInlineCodeCommand,
  toggleOrderedListCommand,
  toggleStrongCommand,
  wrapInHeadingCommand,
} from '@milkdown/kit/preset/commonmark'
import { gfm } from '@milkdown/kit/preset/gfm'
import { callCommand, getMarkdown, setMarkdown } from '@milkdown/kit/utils'
import '@milkdown/kit/prose/view/style/prosemirror.css'
import '@milkdown/kit/prose/tables/style/tables.css'
import NavIcon from './NavIcon.vue'

export type RichFormatAction =
  | 'heading'
  | 'bold'
  | 'italic'
  | 'code'
  | 'bullet'
  | 'ordered'
  | 'quote'

const props = withDefaults(defineProps<{
  modelValue: string
  placeholder?: string
  autofocus?: boolean
}>(), {
  placeholder: '开始输入正文…',
  autofocus: false,
})

const emit = defineEmits<{
  'update:modelValue': [string]
  'ready': []
}>()

const container = ref<HTMLDivElement | null>(null)
const host = ref<HTMLDivElement | null>(null)
const ready = ref(false)
const error = ref('')
const bubble = ref<{ visible: boolean; x: number; y: number }>({ visible: false, x: 0, y: 0 })

let editor: Editor | null = null
let disposed = false
let replacing = false

const isEmpty = computed(() => props.modelValue.trim() === '')

const formatCommands: Record<RichFormatAction, ReturnType<typeof callCommand>> = {
  heading: callCommand(wrapInHeadingCommand.key, 2),
  bold: callCommand(toggleStrongCommand.key),
  italic: callCommand(toggleEmphasisCommand.key),
  code: callCommand(toggleInlineCodeCommand.key),
  bullet: callCommand(toggleBulletListCommand.key),
  ordered: callCommand(toggleOrderedListCommand.key),
  quote: callCommand(toggleBlockquoteCommand.key),
}

const bubbleItems: ReadonlyArray<{ action: RichFormatAction; icon: string; label: string }> = [
  { action: 'bold', icon: 'bold', label: '加粗' },
  { action: 'italic', icon: 'italic', label: '斜体' },
  { action: 'code', icon: 'code', label: '行内代码' },
  { action: 'heading', icon: 'heading', label: '二级标题' },
  { action: 'quote', icon: 'quote', label: '引用' },
  { action: 'bullet', icon: 'list-bullet', label: '无序列表' },
]

function focus(): void {
  if (ready.value) editor?.action((ctx) => ctx.get(editorViewCtx).focus())
}

function format(action: RichFormatAction): void {
  if (!ready.value || !editor) return
  editor.action(formatCommands[action])
  focus()
  window.requestAnimationFrame(updateSelectionBubble)
}

function hideBubble(): void {
  if (bubble.value.visible) {
    bubble.value = { visible: false, x: 0, y: 0 }
  }
}

function updateSelectionBubble(): void {
  if (!ready.value || !host.value || !container.value) {
    hideBubble()
    return
  }
  const selection = window.getSelection()
  if (!selection || selection.isCollapsed || selection.rangeCount === 0) {
    hideBubble()
    return
  }
  const text = selection.toString().trim()
  if (!text) {
    hideBubble()
    return
  }
  const anchorNode = selection.anchorNode
  const focusNode = selection.focusNode
  if (!anchorNode || !focusNode || !host.value.contains(anchorNode) || !host.value.contains(focusNode)) {
    hideBubble()
    return
  }
  const range = selection.getRangeAt(0)
  const rect = range.getBoundingClientRect()
  if (rect.width === 0 && rect.height === 0) {
    hideBubble()
    return
  }
  const hostRect = container.value.getBoundingClientRect()
  const rawX = rect.left + rect.width / 2 - hostRect.left
  const clampedX = Math.max(108, Math.min(hostRect.width - 108, rawX))
  const topOffset = rect.top - hostRect.top - 42
  bubble.value = {
    visible: true,
    x: clampedX,
    y: Math.max(-6, topOffset),
  }
}

function handleEditorKeydown(event: KeyboardEvent): void {
  if (event.key === 'Escape' && bubble.value.visible) {
    hideBubble()
  }
}

function keepLinkInEditor(event: MouseEvent): void {
  if (event.target instanceof Element && event.target.closest('a')) event.preventDefault()
}

watch(() => props.modelValue, (value) => {
  if (!ready.value || !editor || editor.action(getMarkdown()) === value) return
  replacing = true
  try {
    editor.action(setMarkdown(value, { origin: 'workspace' }))
  } finally {
    replacing = false
  }
})

onMounted(async () => {
  const root = host.value
  if (!root) return
  document.addEventListener('selectionchange', updateSelectionBubble)
  const instance = Editor.make().config((ctx) => {
    ctx.set(rootCtx, root)
    ctx.set(rootAttrsCtx, { 'aria-label': '正文编辑区' })
    ctx.set(defaultValueCtx, props.modelValue)
    ctx.set(preserveSourceCtx, true)
    ctx.update(imageSchema.ctx.key, (schema) => (imageContext) => {
      const spec = schema(imageContext)
      return {
        ...spec,
        toDOM: (node) => ['span', {
          'data-markdown-image': node.attrs.src,
          'data-image-alt': node.attrs.alt,
          'data-image-title': node.attrs.title,
        }, node.attrs.alt || '图片'],
        parseDOM: [
          { tag: 'span[data-markdown-image]', getAttrs: (element) => ({
            src: element.getAttribute('data-markdown-image') ?? '',
            alt: element.getAttribute('data-image-alt') ?? '',
            title: element.getAttribute('data-image-title') ?? '',
          }) },
          ...spec.parseDOM ?? [],
        ],
      }
    })
    ctx.set(listenerConfigCtx, { debounce: 0 })
    ctx.get(listenerCtx).markdownUpdated((_ctx, next) => {
      if (!disposed && ready.value && !replacing) emit('update:modelValue', next)
    })
  }).use(commonmark).use(gfm).use(history).use(listener)
  try {
    await instance.create()
    if (disposed) {
      await instance.destroy()
      return
    }
    editor = instance
    editor.action((ctx) => {
      const dom = ctx.get(editorViewCtx).dom
      dom.setAttribute('role', 'textbox')
      dom.setAttribute('aria-label', '正文')
      dom.setAttribute('aria-multiline', 'true')
      dom.setAttribute('spellcheck', 'false')
    })
    ready.value = true
    emit('ready')
    if (props.autofocus) {
      window.requestAnimationFrame(() => {
        if (!disposed) focus()
      })
    }
  } catch {
    if (!disposed) error.value = '无法打开正文编辑器。可在「更多」中切换到 Markdown 源码编辑。'
    await instance.destroy()
  }
})

onBeforeUnmount(() => {
  disposed = true
  document.removeEventListener('selectionchange', updateSelectionBubble)
  void editor?.destroy()
  editor = null
})

defineExpose({ focus, format })
</script>

<template>
  <div
    ref="container"
    class="rich-text-editor"
    :class="{ 'is-empty': isEmpty && ready }"
    :data-placeholder="placeholder"
    @keydown="handleEditorKeydown"
    @focusout="hideBubble"
  >
    <div
      v-if="bubble.visible && ready"
      class="selection-bubble"
      role="toolbar"
      aria-label="选中文字格式"
      :style="{ left: `${bubble.x}px`, top: `${bubble.y}px` }"
    >
      <button
        v-for="item in bubbleItems"
        :key="item.action"
        type="button"
        class="selection-bubble__btn"
        :aria-label="item.label"
        :title="item.label"
        @mousedown.prevent
        @click="format(item.action)"
      >
        <NavIcon :name="item.icon" />
      </button>
    </div>
    <p v-if="error" class="rich-text-editor__status" role="alert">{{ error }}</p>
    <p v-else-if="!ready" class="rich-text-editor__status" role="status">正在载入正文…</p>
    <div
      ref="host"
      class="rich-text-editor__host"
      @click.capture="keepLinkInEditor"
      @auxclick.capture="keepLinkInEditor"
      @mouseup="updateSelectionBubble"
      @keyup="updateSelectionBubble"
    ></div>
  </div>
</template>

<style scoped>
.rich-text-editor {
  position: relative;
}

.rich-text-editor__status {
  margin: 0;
  color: var(--muted);
  font-size: 13px;
}

.rich-text-editor.is-empty::before {
  position: absolute;
  top: 0;
  left: 0;
  color: var(--faint, var(--muted));
  opacity: 0.72;
  pointer-events: none;
  content: attr(data-placeholder);
  font: inherit;
}

.selection-bubble {
  position: absolute;
  z-index: 20;
  display: inline-flex;
  align-items: center;
  gap: 2px;
  padding: 4px;
  border: 1px solid color-mix(in srgb, var(--line) 85%, transparent);
  border-radius: 9px;
  background: var(--paper, var(--surface));
  box-shadow: var(--shadow-md, 0 8px 24px rgba(0, 0, 0, 0.14));
  transform: translateX(-50%);
}

.selection-bubble__btn {
  display: inline-flex;
  align-items: center;
  justify-content: center;
  width: 28px;
  height: 28px;
  padding: 0;
  border: 0;
  border-radius: 6px;
  background: transparent;
  color: var(--text);
  cursor: pointer;
}

.selection-bubble__btn:hover {
  background: var(--hover);
  color: var(--accent);
}

.selection-bubble__btn :deep(svg) {
  width: 15px;
  height: 15px;
}

.rich-text-editor :deep(.ProseMirror) {
  line-height: 1.85;
  min-height: 15rem;
  overflow-wrap: anywhere;
  outline: none;
}

.rich-text-editor :deep(.ProseMirror:focus) {
  outline: none;
}

.rich-text-editor :deep(.ProseMirror > :first-child) {
  margin-top: 0;
}

.rich-text-editor :deep(pre) {
  overflow: auto;
  padding: 0.65rem 0.85rem;
  border-radius: 8px;
  background: var(--sidebar);
}

.rich-text-editor :deep(blockquote) {
  margin-inline: 0;
  border-inline-start: 3px solid color-mix(in srgb, var(--accent) 45%, var(--line));
  padding-inline-start: 0.9rem;
  color: var(--muted);
}

.rich-text-editor :deep(th),
.rich-text-editor :deep(td) {
  border: 1px solid var(--line);
  padding: 0.35rem 0.5rem;
}

.rich-text-editor :deep([data-markdown-image]) {
  color: var(--muted);
}
</style>
