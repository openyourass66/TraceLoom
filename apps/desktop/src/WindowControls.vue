<script setup lang="ts">
import { invoke } from '@tauri-apps/api/core'
import { onBeforeUnmount, onMounted, ref } from 'vue'
import NavIcon from './NavIcon.vue'

const available = ref(false)
const maximized = ref(false)
let resizeFrame = 0

async function control(action: 'minimize' | 'toggle_maximize' | 'close' | 'state' | 'remove_decorations') {
  if (!available.value) return
  try {
    const nextState = await invoke<boolean>('window_control', { action })
    if (typeof nextState === 'boolean') maximized.value = nextState
  } catch {
    // The browser preview has no native window; the Tauri shell reports availability on mount.
  }
}

function syncState() {
  if (resizeFrame) return
  resizeFrame = window.requestAnimationFrame(() => {
    resizeFrame = 0
    void control('state')
  })
}

onMounted(() => {
  available.value = '__TAURI_INTERNALS__' in window
  if (!available.value) return
  void control('remove_decorations')
  window.addEventListener('resize', syncState)
})

onBeforeUnmount(() => {
  if (resizeFrame) window.cancelAnimationFrame(resizeFrame)
  window.removeEventListener('resize', syncState)
})
</script>

<template>
  <div v-if="available" class="window-controls" role="group" aria-label="窗口控制">
    <button type="button" class="window-control" aria-label="最小化" title="最小化" @click="control('minimize')">
      <NavIcon name="window-minimize" />
    </button>
    <button
      type="button"
      class="window-control"
      :aria-label="maximized ? '还原窗口' : '最大化窗口'"
      :title="maximized ? '还原窗口' : '最大化窗口'"
      @click="control('toggle_maximize')"
    >
      <NavIcon :name="maximized ? 'window-restore' : 'window-maximize'" />
    </button>
    <button type="button" class="window-control window-control--close" aria-label="关闭窗口" title="关闭窗口" @click="control('close')">
      <NavIcon name="window-close" />
    </button>
  </div>
</template>

<style scoped>
.window-controls {
  display: flex;
  align-items: stretch;
  align-self: stretch;
  margin: -1px -18px -1px 2px;
}

.window-control {
  display: grid;
  width: 42px;
  min-height: 100%;
  padding: 0;
  place-items: center;
  border: 0;
  background: transparent;
  color: var(--muted);
}

.window-control:hover {
  background: color-mix(in srgb, var(--active) 74%, transparent);
  color: var(--text);
}

.window-control--close:hover {
  background: #c42b1c;
  color: #fff;
}

@media (max-width: 1040px) {
  .window-controls { margin-right: -12px; }
}

@media (max-width: 720px) {
  .window-control { width: 34px; }
}

@media (max-width: 520px) {
  .window-controls { margin-right: -6px; }
  .window-control { width: 30px; }
}
</style>
