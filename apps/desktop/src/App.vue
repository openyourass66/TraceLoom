<script setup lang="ts">
import { invoke } from '@tauri-apps/api/core'
import { computed, onBeforeUnmount, onMounted, ref } from 'vue'

const BACKEND_STATUSES = ['starting', 'ready', 'failed', 'stopped'] as const

type BackendStatus = (typeof BACKEND_STATUSES)[number]

const POLL_INTERVAL_MS = 1000

const statusMessages: Record<BackendStatus, string> = {
  starting: '正在启动…',
  ready: '本地服务已就绪',
  failed: '未能启动',
  stopped: '本地服务已停止',
}

const status = ref<BackendStatus>('starting')
const message = computed(() => statusMessages[status.value])
const guidance = computed(() =>
  status.value === 'failed' || status.value === 'stopped'
    ? '请关闭后重新打开知迹。'
    : '',
)

let timer: ReturnType<typeof setTimeout> | undefined
let disposed = false

function isBackendStatus(value: unknown): value is BackendStatus {
  return (
    typeof value === 'string' &&
    (BACKEND_STATUSES as readonly string[]).includes(value)
  )
}

async function pollStatus(): Promise<void> {
  if (disposed) {
    return
  }

  try {
    const next = await invoke<unknown>('backend_status')
    if (!disposed && isBackendStatus(next)) {
      status.value = next
    }
  } catch {
    if (!disposed) {
      status.value = 'failed'
    }
  } finally {
    if (!disposed) {
      timer = setTimeout(pollStatus, POLL_INTERVAL_MS)
    }
  }
}

onMounted(() => {
  void pollStatus()
})

onBeforeUnmount(() => {
  disposed = true
  if (timer !== undefined) {
    clearTimeout(timer)
    timer = undefined
  }
})
</script>

<template>
  <main class="startup">
    <section class="startup__panel" aria-labelledby="app-title">
      <h1 id="app-title" class="startup__title">知迹</h1>
      <div
        class="startup__status"
        role="status"
        aria-live="polite"
        aria-atomic="true"
      >
        <span
          class="startup__dot"
          :class="`startup__dot--${status}`"
          aria-hidden="true"
        ></span>
        <div class="startup__copy">
          <p class="startup__message">{{ message }}</p>
          <p v-if="guidance" class="startup__guidance">{{ guidance }}</p>
        </div>
      </div>
    </section>
  </main>
</template>
