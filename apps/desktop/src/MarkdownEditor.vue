<script setup lang="ts">
import { markdown } from '@codemirror/lang-markdown'
import { EditorView, minimalSetup } from 'codemirror'
import MarkdownIt from 'markdown-it'
import {
  computed,
  defineAsyncComponent,
  nextTick,
  onBeforeUnmount,
  onMounted,
  ref,
  watch,
} from 'vue'
import type { RichFormatAction, RichFormatState } from './RichTextEditor.vue'

const props = withDefaults(defineProps<{
  modelValue: string
  mode: 'source' | 'rich' | 'preview'
  placeholder?: string
  autofocus?: boolean
}>(), {
  placeholder: '开始输入正文…',
  autofocus: false,
})

const emit = defineEmits<{
  'update:modelValue': [value: string]
  'formatState': [state: RichFormatState]
}>()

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

const editorHost = ref<HTMLDivElement | null>(null)
const RichTextEditor = defineAsyncComponent(() => import('./RichTextEditor.vue'))
const richEditor = ref<{ focus: () => void; format: (action: RichFormatAction) => void } | null>(null)
let view: EditorView | null = null
let applyingExternal = false

const previewHtml = computed(() => md.render(props.modelValue))

function focus(): void {
  if (props.mode === 'rich') {
    richEditor.value?.focus()
    return
  }
  view?.focus()
}

function format(action: RichFormatAction): void {
  if (props.mode === 'rich') {
    richEditor.value?.format(action)
  }
}

defineExpose({ focus, format })

watch(
  () => props.mode,
  (mode) => {
    if (mode !== 'rich') {
      emit('formatState', {
        heading: false,
        bold: false,
        italic: false,
        code: false,
        bullet: false,
        ordered: false,
        quote: false,
      })
    }
    if (mode === 'source') {
      void nextTick(() => view?.requestMeasure())
    }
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
      EditorView.cspNonce.of(document.querySelector<HTMLStyleElement>('#editor-style-nonce')?.nonce ?? ''),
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
  if (props.autofocus && props.mode === 'source') {
    view.focus()
  }
})

onBeforeUnmount(() => {
  view?.destroy()
  view = null
})
</script>

<template>
  <div class="markdown-editor">
    <div v-show="mode === 'source'" ref="editorHost" class="markdown-source"></div>
    <RichTextEditor
      v-if="mode === 'rich'"
      ref="richEditor"
      :model-value="modelValue"
      :placeholder="placeholder"
      :autofocus="autofocus"
      @update:model-value="emit('update:modelValue', $event)"
      @format-state="emit('formatState', $event)"
    />
    <div v-if="mode === 'preview'" class="markdown-preview" role="region" aria-label="Markdown 预览">
      <div v-if="previewHtml" class="md-preview" v-html="previewHtml"></div>
      <p v-else class="empty-preview">正文为空</p>
    </div>
  </div>
</template>
