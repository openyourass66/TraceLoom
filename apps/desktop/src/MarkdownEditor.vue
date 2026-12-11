<script setup lang="ts">
import { markdown } from '@codemirror/lang-markdown'
import { EditorView, minimalSetup } from 'codemirror'
import MarkdownIt from 'markdown-it'
import {
  computed,
  nextTick,
  onBeforeUnmount,
  onMounted,
  ref,
  watch,
} from 'vue'

const props = defineProps<{
  modelValue: string
  documentKey?: string
}>()

const emit = defineEmits<{
  'update:modelValue': [value: string]
}>()

type EditorMode = 'source' | 'preview'

const md = new MarkdownIt({
  html: false,
  linkify: false,
  breaks: false,
  typographer: false,
})

md.renderer.rules.image = (tokens, idx) => {
  const token = tokens[idx]
  const alt = token.content || token.attrGet('alt') || ''
  return md.utils.escapeHtml(String(alt))
}
md.renderer.rules.link_open = () => ''
md.renderer.rules.link_close = () => ''

const mode = ref<EditorMode>('source')
const editorHost = ref<HTMLDivElement | null>(null)
let view: EditorView | null = null
let applyingExternal = false

const previewHtml = computed(() => md.render(props.modelValue))

function showSource(): void {
  mode.value = 'source'
  void nextTick(() => view?.requestMeasure())
}

function showPreview(): void {
  mode.value = 'preview'
}

watch(
  () => props.documentKey,
  () => {
    mode.value = 'source'
    if (!view) {
      return
    }
    view.dispatch({
      selection: { anchor: 0 },
      scrollIntoView: true,
    })
  },
)

watch(
  () => props.modelValue,
  (next) => {
    if (!view) {
      return
    }

    const current = view.state.doc.toString()
    if (current === next) {
      return
    }
    if (current.replace(/\r\n?/g, '\n') === next) {
      return
    }

    const anchor = Math.min(view.state.selection.main.anchor, next.length)
    applyingExternal = true
    try {
      view.dispatch({
        changes: { from: 0, to: current.length, insert: next },
        selection: { anchor },
      })
    } finally {
      applyingExternal = false
    }
  },
)

onMounted(() => {
  if (!editorHost.value) {
    return
  }

  view = new EditorView({
    doc: props.modelValue,
    extensions: [
      minimalSetup,
      markdown(),
      EditorView.lineWrapping,
      EditorView.contentAttributes.of({
        'aria-label': 'Markdown 正文',
        'aria-multiline': 'true',
        role: 'textbox',
        spellcheck: 'false',
        autocapitalize: 'off',
      }),
      EditorView.updateListener.of((update) => {
        if (!update.docChanged || applyingExternal) {
          return
        }
        const next = update.state.doc.toString().replace(/\r\n?/g, '\n')
        emit('update:modelValue', next)
      }),
    ],
    parent: editorHost.value,
  })
})

onBeforeUnmount(() => {
  view?.destroy()
  view = null
})
</script>

<template>
  <div class="markdown-editor">
    <div class="markdown-editor__toolbar">
      <div
        class="markdown-editor__modes"
        role="group"
        aria-label="正文显示方式"
      >
        <button
          type="button"
          class="markdown-editor__mode"
          :aria-pressed="mode === 'source'"
          @click="showSource"
        >
          源码
        </button>
        <button
          type="button"
          class="markdown-editor__mode"
          :aria-pressed="mode === 'preview'"
          @click="showPreview"
        >
          预览
        </button>
      </div>
    </div>

    <div v-show="mode === 'source'" class="markdown-editor__source">
      <div ref="editorHost" class="markdown-editor__host"></div>
    </div>

    <div
      v-if="mode === 'preview'"
      class="markdown-editor__preview"
      role="region"
      aria-label="Markdown 预览"
    >
      <div v-if="previewHtml" class="md-preview" v-html="previewHtml"></div>
      <p v-else class="markdown-editor__empty">正文为空。</p>
    </div>
  </div>
</template>
