<script setup lang="ts">
import { onBeforeUnmount, onMounted, ref, watch } from 'vue'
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

const props = defineProps<{ modelValue: string }>()
const emit = defineEmits<{ 'update:modelValue': [string] }>()
const host = ref<HTMLDivElement | null>(null)
const ready = ref(false)
const error = ref('')
let editor: Editor | null = null
let disposed = false
let replacing = false

const toolbar = [
  { label: '二级标题', run: callCommand(wrapInHeadingCommand.key, 2) },
  { label: '加粗', run: callCommand(toggleStrongCommand.key) },
  { label: '斜体', run: callCommand(toggleEmphasisCommand.key) },
  { label: '代码', run: callCommand(toggleInlineCodeCommand.key) },
  { label: '无序列表', run: callCommand(toggleBulletListCommand.key) },
  { label: '有序列表', run: callCommand(toggleOrderedListCommand.key) },
  { label: '引用', run: callCommand(toggleBlockquoteCommand.key) },
]

function focus(): void {
  if (ready.value) editor?.action((ctx) => ctx.get(editorViewCtx).focus())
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
  const instance = Editor.make().config((ctx) => {
    ctx.set(rootCtx, root)
    ctx.set(rootAttrsCtx, { 'aria-label': '富文本编辑区' })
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
      dom.setAttribute('aria-label', '富文本正文')
      dom.setAttribute('aria-multiline', 'true')
      dom.setAttribute('spellcheck', 'false')
    })
    ready.value = true
  } catch {
    if (!disposed) error.value = '无法打开富文本编辑器。请切回 Markdown 编辑。'
    await instance.destroy()
  }
})

onBeforeUnmount(() => {
  disposed = true
  void editor?.destroy()
  editor = null
})

defineExpose({ focus })
</script>

<template>
  <div class="rich-text-editor">
    <div v-if="ready" class="rich-toolbar" role="group" aria-label="富文本格式">
      <button v-for="item in toolbar" :key="item.label" type="button" class="button" @mousedown.prevent @click="editor?.action(item.run); focus()">
        {{ item.label }}
      </button>
    </div>
    <p v-if="error" role="alert">{{ error }}</p>
    <p v-else-if="!ready" role="status">正在打开富文本编辑器…</p>
    <div ref="host" @click.capture="keepLinkInEditor" @auxclick.capture="keepLinkInEditor"></div>
  </div>
</template>

<style scoped>
.rich-toolbar { display: flex; flex-wrap: wrap; gap: .3rem; padding: .25rem 0 .75rem; }
.rich-toolbar button { font-size: .85rem; }
.rich-text-editor :deep(.ProseMirror) { line-height: 1.65; min-height: 13rem; overflow-wrap: anywhere; outline-offset: 5px; }
.rich-text-editor :deep(pre) { overflow: auto; padding: .65rem .8rem; background: var(--sidebar); }
.rich-text-editor :deep(blockquote) { margin-inline: 0; border-inline-start: 3px solid var(--line); padding-inline-start: .8rem; }
.rich-text-editor :deep(th), .rich-text-editor :deep(td) { border: 1px solid var(--line); padding: .3rem; }
.rich-text-editor :deep([data-markdown-image]) { color: var(--muted); }
</style>
