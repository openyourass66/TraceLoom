<script setup lang="ts">
import { computed, onBeforeUnmount, onMounted, ref, watch } from 'vue'
import { version } from '../package.json'
import WindowControls from './WindowControls.vue'

type BackendStatus = 'starting' | 'ready' | 'failed' | 'stopped'

const props = defineProps<{ status: BackendStatus }>()
const emit = defineEmits<{ finished: [] }>()

/** 服务秒起时也保留短暂展示，避免启动页一闪而过。 */
const MIN_VISIBLE_MS = 900
const TICK_MS = 120
const SLOW_HINT_MS = 6000
const COMPLETE_HOLD_MS = 360

const progress = ref(0.06)
const slow = ref(false)
const startedAt = Date.now()
let tickTimer: ReturnType<typeof setInterval> | undefined
let slowTimer: ReturnType<typeof setTimeout> | undefined
let finishTimer: ReturnType<typeof setTimeout> | undefined
let finishing = false

const failed = computed(() => props.status === 'failed' || props.status === 'stopped')

const message = computed(() => {
  if (props.status === 'failed') return '本地服务未能启动'
  if (props.status === 'stopped') return '本地服务已停止'
  if (props.status === 'ready' || finishing) return '准备就绪'
  return '正在启动本地服务…'
})

const hint = computed(() => {
  if (failed.value) return '请关闭后重新打开知迹。'
  if (slow.value && props.status === 'starting') return '首次启动需要准备本地数据，请稍候。'
  return ''
})

const progressPercent = computed(() => Math.round(progress.value * 100))

function stopTimers(): void {
  if (tickTimer !== undefined) clearInterval(tickTimer)
  if (slowTimer !== undefined) clearTimeout(slowTimer)
  tickTimer = undefined
  slowTimer = undefined
}

/** 后端只报告启动状态，没有细分进度；进度条逐步逼近 90%，就绪后补满。 */
function tick(): void {
  if (props.status !== 'starting') return
  progress.value += (0.9 - progress.value) * 0.045
}

function finish(): void {
  if (finishing) return
  finishing = true
  stopTimers()
  const wait = Math.max(0, MIN_VISIBLE_MS - (Date.now() - startedAt))
  finishTimer = setTimeout(() => {
    progress.value = 1
    finishTimer = setTimeout(() => emit('finished'), COMPLETE_HOLD_MS)
  }, wait)
}

watch(
  () => props.status,
  (next) => {
    if (next === 'ready') finish()
    else if (next === 'failed' || next === 'stopped') stopTimers()
  },
)

onMounted(() => {
  if (props.status === 'ready') {
    finish()
    return
  }
  if (failed.value) return
  tickTimer = setInterval(tick, TICK_MS)
  slowTimer = setTimeout(() => { slow.value = true }, SLOW_HINT_MS)
})

onBeforeUnmount(() => {
  stopTimers()
  if (finishTimer !== undefined) clearTimeout(finishTimer)
})
</script>

<template>
  <div class="splash" :class="{ 'splash--failed': failed }" data-tauri-drag-region>
    <header class="splash__bar" data-tauri-drag-region>
      <img class="splash__logo" src="/favicon.png" alt="" width="28" height="28" draggable="false" />
      <div class="splash__bar-end" data-tauri-drag-region>
        <span class="splash__version">v{{ version }}</span>
        <WindowControls />
      </div>
    </header>

    <main class="splash__stage" data-tauri-drag-region>
      <svg class="splash__orbits" viewBox="0 0 520 360" aria-hidden="true">
        <g class="splash__orbit splash__orbit--a">
          <ellipse cx="260" cy="180" rx="214" ry="128" transform="rotate(-14 260 180)" />
        </g>
        <g class="splash__orbit splash__orbit--b">
          <ellipse cx="260" cy="180" rx="196" ry="150" transform="rotate(22 260 180)" />
          <circle class="splash__satellite" cx="318" cy="36" r="3" />
        </g>
      </svg>

      <h1 class="splash__wordmark" aria-label="知迹">
        <span class="splash__glyph splash__glyph--solid" aria-hidden="true">知</span>
        <span class="splash__glyph splash__glyph--outline" aria-hidden="true">迹</span>
      </h1>
      <p class="splash__tagline" aria-hidden="true">TRACELOOM</p>

      <div class="splash__status" role="status" aria-live="polite">
        <p class="splash__message">{{ message }}</p>
        <p v-if="hint" class="splash__hint">{{ hint }}</p>
      </div>
    </main>

    <footer class="splash__footer" data-tauri-drag-region>
      <div
        class="splash__progress"
        role="progressbar"
        aria-label="启动进度"
        aria-valuemin="0"
        aria-valuemax="100"
        :aria-valuenow="progressPercent"
      >
        <span class="splash__progress-fill" :style="{ transform: `scaleX(${progress})` }" />
      </div>
    </footer>
  </div>
</template>

<style scoped>
.splash {
  position: fixed;
  inset: 0;
  z-index: 1000;
  display: grid;
  grid-template-rows: auto 1fr auto;
  overflow: hidden;
  background:
    radial-gradient(ellipse 60% 50% at 50% 46%, color-mix(in srgb, var(--accent) 3%, transparent), transparent 72%),
    var(--surface);
  color: var(--text);
  user-select: none;
}

.splash__bar {
  display: flex;
  height: 40px;
  align-items: stretch;
  justify-content: space-between;
  padding: 0 18px 0 32px;
}

.splash__logo {
  align-self: flex-end;
  width: 28px;
  height: 28px;
  border-radius: 7px;
  pointer-events: none;
}

.splash__bar-end {
  display: flex;
  align-items: stretch;
  gap: 14px;
}

.splash__version {
  align-self: center;
  color: color-mix(in srgb, var(--muted) 72%, var(--surface));
  font: 12px/1 "Cascadia Mono", Consolas, monospace;
  letter-spacing: 0.08em;
}

.splash__stage {
  position: relative;
  display: grid;
  align-content: center;
  justify-items: center;
  min-height: 0;
  padding: 0 24px;
}

.splash__orbits {
  position: absolute;
  top: 50%;
  left: 50%;
  width: min(520px, 86vw);
  height: auto;
  transform: translate(-50%, -54%);
  overflow: visible;
  pointer-events: none;
}

.splash__orbit {
  transform-box: view-box;
  transform-origin: 260px 180px;
}

.splash__orbit ellipse {
  fill: none;
  stroke: color-mix(in srgb, var(--accent) 16%, var(--surface));
  stroke-width: 1;
}

.splash__orbit--a { animation: splash-spin 64s linear infinite; }
.splash__orbit--b { animation: splash-spin 42s linear infinite reverse; }

.splash__satellite {
  fill: color-mix(in srgb, var(--accent) 48%, var(--surface));
}

.splash__wordmark {
  position: relative;
  display: flex;
  margin: 0;
  gap: 0.12em;
  font: 400 clamp(56px, 11vw, 96px)/1.1 var(--serif);
  letter-spacing: 0.04em;
}

.splash__glyph--solid {
  color: var(--accent);
}

.splash__glyph--outline {
  color: transparent;
  -webkit-text-stroke: 1px color-mix(in srgb, var(--accent) 62%, var(--surface));
}

.splash__tagline {
  position: relative;
  margin: 6px 0 0;
  color: color-mix(in srgb, var(--accent) 52%, var(--surface));
  font-size: 11px;
  letter-spacing: 0.62em;
  text-indent: 0.62em;
}

.splash__status {
  position: relative;
  min-height: 52px;
  margin-top: 30px;
  text-align: center;
}

.splash__message {
  margin: 0;
  color: var(--muted);
  font-size: 13px;
  letter-spacing: 0.12em;
}

.splash__hint {
  margin: 6px 0 0;
  color: color-mix(in srgb, var(--muted) 72%, var(--surface));
  font-size: 12px;
}

.splash--failed .splash__message {
  color: var(--error);
}

.splash__footer {
  display: grid;
  justify-items: center;
  padding: 0 24px 72px;
}

.splash__progress {
  width: min(270px, 60vw);
  height: 3px;
  overflow: hidden;
  border-radius: 999px;
  background: color-mix(in srgb, var(--muted) 12%, var(--surface));
}

.splash__progress-fill {
  display: block;
  height: 100%;
  border-radius: inherit;
  background: color-mix(in srgb, var(--accent) 58%, var(--surface));
  transform-origin: left center;
  transition: transform 0.32s ease-out;
}

.splash--failed .splash__progress-fill {
  background: var(--error-line);
}

.splash-fade-leave-active {
  transition: opacity 0.42s ease, transform 0.42s ease;
}

.splash-fade-leave-to {
  opacity: 0;
  transform: scale(1.015);
}

@keyframes splash-spin {
  to { transform: rotate(360deg); }
}

@media (prefers-reduced-motion: reduce) {
  .splash__orbit { animation: none; }
  .splash__progress-fill { transition: none; }
}

:root[data-motion="reduce"] .splash__orbit { animation: none; }

@media (max-height: 460px) {
  .splash__footer { padding-bottom: 32px; }
  .splash__status { margin-top: 18px; }
}
</style>
