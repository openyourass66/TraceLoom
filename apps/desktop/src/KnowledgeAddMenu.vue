<script setup lang="ts">
import { nextTick, ref, watch } from 'vue'
import NavIcon from './NavIcon.vue'

const props = defineProps<{ open: boolean; disabled?: boolean }>()
const emit = defineEmits<{
  close: []
  files: []
  folder: []
  watch: []
  web: []
  clipboard: []
  chat: []
}>()

const dialog = ref<HTMLDialogElement | null>(null)

watch(() => props.open, async open => {
  if (!open) return
  await nextTick()
  dialog.value?.showModal()
}, { immediate: true })

function choose(action: 'files' | 'folder' | 'watch' | 'web' | 'clipboard' | 'chat'): void {
  if (props.disabled) return
  dialog.value?.close()
  switch (action) {
    case 'files': emit('files'); break
    case 'folder': emit('folder'); break
    case 'watch': emit('watch'); break
    case 'web': emit('web'); break
    case 'clipboard': emit('clipboard'); break
    case 'chat': emit('chat'); break
  }
}
</script>

<template>
  <Teleport to="body">
    <dialog
      v-if="open"
      ref="dialog"
      class="confirmation-dialog knowledge-add-dialog"
      aria-labelledby="knowledge-add-title"
      @close="emit('close')"
    >
      <header class="dialog__header">
        <div>
          <p class="kicker">Collect</p>
          <h2 id="knowledge-add-title">添加资料</h2>
        </div>
        <button type="button" class="button" @click="dialog?.close()">关闭</button>
      </header>
      <div class="knowledge-add-grid">
        <button type="button" :disabled="disabled" @click="choose('files')">
          <NavIcon name="import" /><span><strong>导入文件</strong><small>图片、文档、音视频等</small></span>
        </button>
        <button type="button" :disabled="disabled" @click="choose('folder')">
          <NavIcon name="folder" /><span><strong>导入文件夹</strong><small>复制一份到资料库</small></span>
        </button>
        <button type="button" :disabled="disabled" @click="choose('watch')">
          <NavIcon name="timeline" /><span><strong>监控文件夹</strong><small>新增文件持续复制进资料库</small></span>
        </button>
        <button type="button" :disabled="disabled" @click="choose('web')">
          <NavIcon name="search" /><span><strong>导入网页</strong><small>保存正文、网址和原始页面</small></span>
        </button>
        <button type="button" :disabled="disabled" @click="choose('clipboard')">
          <NavIcon name="note" /><span><strong>导入剪贴板</strong><small>把复制的文字变成笔记</small></span>
        </button>
        <button type="button" :disabled="disabled" @click="choose('chat')">
          <NavIcon name="assistant" /><span><strong>导入聊天记录</strong><small>ChatGPT、QQ、微信导出文件</small></span>
        </button>
      </div>
    </dialog>
  </Teleport>
</template>

<style scoped>
.knowledge-add-dialog { width: min(720px, calc(100vw - 32px)); }
.knowledge-add-grid { display: grid; grid-template-columns: repeat(2, minmax(0, 1fr)); gap: 8px; padding: 2px 20px 22px; }
.knowledge-add-grid button {
  display: flex;
  min-width: 0;
  align-items: center;
  gap: 12px;
  padding: 14px;
  border: 1px solid var(--line);
  border-radius: 12px;
  background: color-mix(in srgb, var(--paper) 78%, transparent);
  color: var(--text);
  text-align: left;
}
.knowledge-add-grid button:hover { border-color: color-mix(in srgb, var(--accent) 40%, var(--line)); background: var(--paper); }
.knowledge-add-grid button > :deep(svg) { width: 22px; height: 22px; flex: 0 0 auto; color: var(--accent); }
.knowledge-add-grid span { display: grid; min-width: 0; gap: 2px; }
.knowledge-add-grid strong { font-size: 12px; }
.knowledge-add-grid small { overflow: hidden; color: var(--muted); font-size: 10px; text-overflow: ellipsis; white-space: nowrap; }
@media (max-width: 560px) {
  .knowledge-add-grid { grid-template-columns: 1fr; }
}
</style>
