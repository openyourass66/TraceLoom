<script setup lang="ts">
import { computed, ref, watch } from 'vue'
import { Channel, invoke } from '@tauri-apps/api/core'
import MarkdownIt from 'markdown-it'
import { updateInProgress, updateDialogOpen as visible, type UpdateCheckResult } from './update'

const props = defineProps<{ update: UpdateCheckResult, blocked: boolean }>()
const markdown = new MarkdownIt({ html: false, breaks: true }).disable(['image', 'link', 'autolink'])
const notes = computed(() => markdown.render(props.update.notes || '此版本未附带更新说明。'))
const phase = ref<'idle' | 'download' | 'verify' | 'waiting' | 'install' | 'error'>('idle')
const received = ref(0)
const total = ref(0)
const speed = ref(0)
const cancelled = ref(false)
const mb = (bytes: number) => (bytes / 1048576).toFixed(1)
const title = computed(() => ({
  idle: '发现新版本', download: '正在下载更新', verify: '正在验证更新包',
  waiting: '更新已就绪', install: '正在安装更新', error: '更新失败',
})[phase.value])

async function download() {
  updateInProgress.value = true
  phase.value = 'download'
  cancelled.value = false
  received.value = total.value = speed.value = 0
  const start = performance.now()
  const progress = new Channel<{ received: number, total?: number, verifying?: boolean }>()
  progress.onmessage = data => {
    if (phase.value !== 'download') return
    if (data.verifying) { phase.value = 'verify'; return }
    received.value = data.received
    total.value = data.total || 0
    speed.value = received.value * 1000 / Math.max(performance.now() - start, 1)
  }
  try {
    await invoke('download_update', { version: props.update.latest_version, progress })
    phase.value = cancelled.value ? 'idle' : 'waiting'
  } catch {
    phase.value = cancelled.value ? 'idle' : 'error'
    visible.value = true
  }
}

function cancel() {
  cancelled.value = true
  void invoke('cancel_update')
}

watch([phase, () => props.blocked], async () => {
  if (phase.value === 'idle' || phase.value === 'error') updateInProgress.value = false
  if (phase.value !== 'waiting') return
  visible.value = true
  if (props.blocked) return
  phase.value = 'install'
  try { await invoke('install_update') }
  catch { phase.value = 'error' }
})
</script>

<template>
  <Teleport to="body">
    <div v-if="visible" class="dialog-backdrop update-overlay">
      <section class="dialog update-dialog" role="dialog" aria-modal="true" aria-labelledby="update-title">
        <header class="dialog__header">
          <h2 id="update-title">{{ title }}</h2>
          <button v-if="phase !== 'install'" type="button" class="button" aria-label="关闭" @click="visible = false">×</button>
        </header>
        <div class="dialog__body update-dialog__body">
          <p class="update-dialog__meta">当前版本 v{{ update.current_version }} → 最新版本 v{{ update.latest_version }}</p>
          <div v-if="phase === 'idle'" class="update-dialog__notes" v-html="notes" />
          <template v-if="phase === 'download'">
            <progress :value="total ? received : undefined" :max="total || 1" />
            <span>{{ mb(received) }} MB
              <template v-if="total"> / {{ mb(total) }} MB · {{ Math.floor(received * 100 / total) }}%</template>
              · {{ mb(speed) }} MB/s
            </span>
          </template>
          <p v-if="phase === 'error'" role="alert">更新未完成，请检查网络和磁盘空间后重试。未通过签名验证的安装包不会运行。</p>
          <p v-else-if="phase === 'waiting'">请返回应用保存修改或等待任务完成，随后将自动安装并重启。</p>
          <p v-else-if="phase === 'install'">知迹即将退出，安装完成后将自动重启。</p>
          <p v-else class="update-dialog__meta">下载并验证通过后将自动安装并重启知迹。</p>
          <footer class="update-dialog__actions">
            <template v-if="phase === 'idle' || phase === 'error'">
              <button class="button" @click="visible = false">稍后提醒</button>
              <button class="button button--primary" @click="download">{{ phase === 'error' ? '重试' : '立即更新' }}</button>
            </template>
            <template v-if="phase === 'download'">
              <button class="button" :disabled="cancelled" @click="cancel">取消下载</button>
              <button class="button button--primary" @click="visible = false">后台下载</button>
            </template>
            <button v-if="phase === 'waiting'" class="button" @click="visible = false">返回应用</button>
          </footer>
        </div>
      </section>
    </div>
  </Teleport>
</template>

<style scoped>
.update-overlay { z-index: 10000; }
progress { width: 100%; accent-color: var(--accent); }
footer { justify-content: flex-end; }
.update-dialog {
  width: min(520px, calc(100vw - 2rem));
}

.update-dialog__body {
  display: grid;
  gap: 12px;
}

.update-dialog__meta {
  margin: 0;
  color: var(--muted);
  font-size: 12px;
}

.update-dialog__notes {
  margin: 0;
  padding: 12px;
  border: 1px solid var(--line);
  border-radius: 8px;
  background: var(--panel);
  color: var(--text);
  font: 12px/1.65 var(--sans, inherit);
  overflow-wrap: anywhere;
  max-height: 240px;
  overflow: auto;
}

.update-dialog__actions {
  display: flex;
  flex-wrap: wrap;
  gap: 8px;
}
</style>
