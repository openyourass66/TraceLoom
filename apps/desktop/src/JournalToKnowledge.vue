<script setup lang="ts">
import { computed, nextTick, onMounted, ref } from 'vue'
import NavIcon from './NavIcon.vue'
import {
  copyJournalToKnowledge,
  isWorkspaceError,
  type Entry,
  type KnowledgeFolder,
} from './workspace'

const props = defineProps<{
  journal: { id: string; title: string; event_date: string | null }
  folders: KnowledgeFolder[]
  inboxId: string
  ready: boolean
}>()
const emit = defineEmits<{ close: []; copied: [entry: Entry] }>()

const dialog = ref<HTMLDialogElement | null>(null)
const title = ref(props.journal.title.trim() || `${props.journal.event_date || '未标日期'} 日记`)
const folderId = ref(props.inboxId)
const includeSummary = ref(false)
const busy = ref(false)
const error = ref('')

const folderOptions = computed(() =>
  [...props.folders].sort((left, right) => left.depth - right.depth || left.name.localeCompare(right.name, 'zh-CN')),
)

function describe(cause: unknown): string {
  if (isWorkspaceError(cause, 'JOURNAL_SCOPE_INVALID')) return '当前内容不是可复制的日记。'
  if (isWorkspaceError(cause, 'KNOWLEDGE_FOLDER_NOT_FOUND')) return '目标资料文件夹已不存在，请重新选择。'
  if (isWorkspaceError(cause, 'DERIVED_PRIVACY_REQUIRED')) return '私密来源的副本必须保留原隐私等级。'
  return '收进知识库失败，请稍后重试。'
}

async function submit(): Promise<void> {
  if (busy.value || !props.ready) return
  busy.value = true
  error.value = ''
  try {
    const copied = await copyJournalToKnowledge({
      journal_id: props.journal.id,
      folder_id: folderId.value || null,
      title: title.value.trim(),
      include_summary: includeSummary.value,
    })
    emit('copied', copied)
    dialog.value?.close()
  } catch (cause) {
    error.value = describe(cause)
  } finally {
    busy.value = false
  }
}

onMounted(async () => {
  await nextTick()
  dialog.value?.showModal()
})
</script>

<template>
  <Teleport to="body">
    <dialog
      ref="dialog"
      class="confirmation-dialog journal-copy-dialog"
      aria-labelledby="journal-copy-title"
      @close="emit('close')"
      @cancel="busy && $event.preventDefault()"
    >
      <header class="dialog__header">
        <div>
          <p class="kicker">Knowledge snapshot</p>
          <h2 id="journal-copy-title">收进知识库</h2>
        </div>
        <button type="button" class="button" :disabled="busy" @click="dialog?.close()">关闭</button>
      </header>
      <form class="dialog__body journal-copy-form" @submit.prevent="submit">
        <p class="journal-copy-note">
          会创建一条独立知识资料，复制当前正文和附件，并保留来源日记。日记原文不会被移动或删除，标签不会合并。
        </p>
        <label>
          <span>知识资料标题</span>
          <input v-model="title" type="text" maxlength="300" required autofocus />
        </label>
        <label>
          <span>放入资料文件夹</span>
          <select v-model="folderId" :disabled="busy">
            <option v-for="folder in folderOptions" :key="folder.id" :value="folder.id">
              {{ '　'.repeat(folder.depth) }}{{ folder.name }}
            </option>
          </select>
        </label>
        <label class="journal-copy-summary">
          <input v-model="includeSummary" type="checkbox" :disabled="busy" />
          <span>若当前版本已有 AI 摘要，一并写入副本</span>
        </label>
        <p v-if="error" class="journal-copy-error" role="alert">{{ error }}</p>
        <footer>
          <button type="button" class="button" :disabled="busy" @click="dialog?.close()">取消</button>
          <button type="submit" class="button button--primary" :disabled="busy || !ready || !title.trim()">
            <NavIcon name="note" />{{ busy ? '正在创建…' : '创建独立副本' }}
          </button>
        </footer>
      </form>
    </dialog>
  </Teleport>
</template>

<style scoped>
.journal-copy-dialog { width: min(520px, calc(100vw - 32px)); }
.journal-copy-form { display: grid; gap: 14px; padding: 2px 20px 20px; }
.journal-copy-form label { display: grid; gap: 6px; }
.journal-copy-form label > span { color: var(--muted); font-size: 12px; }
.journal-copy-note { margin: 0; color: var(--muted); line-height: 1.7; }
.journal-copy-summary { grid-template-columns: auto 1fr; align-items: start; }
.journal-copy-summary > span { color: var(--text) !important; font-size: 13px !important; }
.journal-copy-error { margin: 0; color: var(--danger); }
.journal-copy-form footer { display: flex; justify-content: flex-end; gap: 8px; }
</style>
