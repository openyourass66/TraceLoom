<script setup lang="ts">
import { computed, onBeforeUnmount, onMounted, ref, watch } from 'vue'
import { defaultValueCtx, Editor, editorViewCtx, preserveSourceCtx, rootAttrsCtx, rootCtx } from '@milkdown/kit/core'
import { history } from '@milkdown/kit/plugin/history'
import { listener, listenerConfigCtx, listenerCtx } from '@milkdown/kit/plugin/listener'
import {
  commonmark,
  getCommonmarkFormat,
  imageSchema,
  toggleBlockquoteCommand,
  toggleBulletListCommand,
  toggleEmphasisCommand,
  toggleInlineCodeCommand,
  toggleOrderedListCommand,
  toggleStrongCommand,
  turnIntoTextCommand,
  wrapInHeadingCommand,
} from '@milkdown/kit/preset/commonmark'
import { gfm } from '@milkdown/kit/preset/gfm'
import { callCommand, getMarkdown, setMarkdown } from '@milkdown/kit/utils'
import '@milkdown/kit/prose/view/style/prosemirror.css'
import '@milkdown/kit/prose/tables/style/tables.css'

export type RichFormatAction =
  | 'heading'
  | 'bold'
  | 'italic'
  | 'code'
  | 'bullet'
  | 'ordered'
  | 'quote'

export type RichFormatState = Record<RichFormatAction, boolean>

function emptyRichFormatState(): RichFormatState {
  return {
    heading: false,
    bold: false,
    italic: false,
    code: false,
    bullet: false,
    ordered: false,
    quote: false,
  }
}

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
  'formatState': [RichFormatState]
  'ready': []
}>()

const host = ref<HTMLDivElement | null>(null)
const ready = ref(false)
const error = ref('')

let editor: Editor | null = null
let disposed = false
let replacing = false
let lastFormatState = emptyRichFormatState()

const isEmpty = computed(() => props.modelValue.trim() === '')

const formatCommands: Record<Exclude<RichFormatAction, 'heading'>, ReturnType<typeof callCommand>> = {
  bold: callCommand(toggleStrongCommand.key),
  italic: callCommand(toggleEmphasisCommand.key),
  code: callCommand(toggleInlineCodeCommand.key),
  bullet: callCommand(toggleBulletListCommand.key),
  ordered: callCommand(toggleOrderedListCommand.key),
  quote: callCommand(toggleBlockquoteCommand.key),
}

function sameFormatState(a: RichFormatState, b: RichFormatState): boolean {
  return a.heading === b.heading
    && a.bold === b.bold
    && a.italic === b.italic
    && a.code === b.code
    && a.bullet === b.bullet
    && a.ordered === b.ordered
    && a.quote === b.quote
}

function syncFormatState(): void {
  if (disposed || !ready.value || !editor) return
  const next = editor.action((ctx) => {
    const view = ctx.get(editorViewCtx)
    const state = getCommonmarkFormat(ctx, view.state)
    return {
      heading: state.headingLevel === 2,
      bold: state.strong,
      italic: state.emphasis,
      code: state.inlineCode,
      bullet: state.list === 'bullet',
      ordered: state.list === 'ordered',
      quote: state.blockquote,
    } satisfies RichFormatState
  })
  if (!sameFormatState(lastFormatState, next)) {
    lastFormatState = next
    emit('formatState', next)
  }
}

function focus(): void {
  if (ready.value) editor?.action((ctx) => ctx.get(editorViewCtx).focus())
}

function format(action: RichFormatAction): void {
  if (!ready.value || !editor) return
  editor.action((ctx) => {
    const view = ctx.get(editorViewCtx)
    if (!view.hasFocus()) view.focus()
  })
  if (action === 'heading') {
    const isH2 = editor.action((ctx) => getCommonmarkFormat(ctx).headingLevel === 2)
    editor.action(isH2 ? callCommand(turnIntoTextCommand.key) : callCommand(wrapInHeadingCommand.key, 2))
  } else {
    editor.action(formatCommands[action])
  }
  focus()
  syncFormatState()
}

function handleSelectionChange(): void {
  if (!ready.value || !host.value) return
  const selection = window.getSelection()
  const anchorNode = selection?.anchorNode
  if (anchorNode && host.value.contains(anchorNode)) {
    syncFormatState()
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
  document.addEventListener('selectionchange', handleSelectionChange)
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
    const l = ctx.get(listenerCtx)
    l.markdownUpdated((_ctx, next) => {
      if (!disposed && ready.value && !replacing) emit('update:modelValue', next)
    })
    l.updated(() => {
      syncFormatState()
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
    syncFormatState()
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
  document.removeEventListener('selectionchange', handleSelectionChange)
  void editor?.destroy()
  editor = null
})

defineExpose({ focus, format })
</script>

<template>
  <div
    class="rich-text-editor"
    :class="{ 'is-empty': isEmpty && ready }"
    :data-placeholder="placeholder"
  >
    <p v-if="error" class="rich-text-editor__status" role="alert">{{ error }}</p>
    <p v-else-if="!ready" class="rich-text-editor__status" role="status">正在载入正文…</p>
    <div
      ref="host"
      class="rich-text-editor__host"
      @click.capture="keepLinkInEditor"
      @auxclick.capture="keepLinkInEditor"
      @focusin="syncFormatState"
      @mouseup="syncFormatState"
      @keyup="syncFormatState"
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

.rich-text-editor :deep(h1),
.rich-text-editor :deep(h2),
.rich-text-editor :deep(h3) {
  margin: 1.2em 0 0.45em;
  color: var(--text);
  font-weight: 650;
  line-height: 1.35;
}

.rich-text-editor :deep(h1) {
  font-size: 1.6em;
}

.rich-text-editor :deep(h2) {
  font-size: 1.35em;
}

.rich-text-editor :deep(h3) {
  font-size: 1.15em;
}

.rich-text-editor :deep(ul),
.rich-text-editor :deep(ol) {
  margin: 0.4em 0 0.8em;
  padding-inline-start: 1.5em;
}

.rich-text-editor :deep(code) {
  padding: 0.1em 0.35em;
  border-radius: 4px;
  background: color-mix(in srgb, var(--line) 45%, transparent);
  font-family: "Cascadia Mono", Consolas, "Microsoft YaHei UI", monospace;
  font-size: 0.88em;
}

.rich-text-editor :deep(pre) {
  overflow: auto;
  padding: 0.65rem 0.85rem;
  border-radius: 8px;
  background: var(--sidebar);
}

.rich-text-editor :deep(pre code) {
  padding: 0;
  background: transparent;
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
