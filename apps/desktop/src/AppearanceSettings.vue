<script setup lang="ts">
import { onBeforeUnmount, onMounted, ref, watch } from 'vue'

type Palette = 'blue' | 'red' | 'apricot' | 'gray' | 'violet'
type Mode = 'system' | 'light' | 'dark'

const STORAGE_KEY = 'zhiji.appearance'

const paletteOptions: { value: Palette; label: string }[] = [
  { value: 'blue', label: '黛蓝' },
  { value: 'red', label: '朱砂' },
  { value: 'apricot', label: '暖杏' },
  { value: 'gray', label: '墨灰' },
  { value: 'violet', label: '雾紫' },
]

const modeOptions: { value: Mode; label: string }[] = [
  { value: 'system', label: '跟随系统' },
  { value: 'light', label: '浅色' },
  { value: 'dark', label: '深色' },
]

const dialog = ref<HTMLDialogElement | null>(null)
const palette = ref<Palette>('blue')
const mode = ref<Mode>('system')
const reduceMotion = ref(false)
const storageFailed = ref(false)
const systemDark = ref(false)
let media: MediaQueryList | null = null

function isPalette(value: unknown): value is Palette {
  return paletteOptions.some(option => option.value === value)
}

function isMode(value: unknown): value is Mode {
  return modeOptions.some(option => option.value === value)
}

function readPreference(): void {
  try {
    const raw = localStorage.getItem(STORAGE_KEY)
    if (!raw) return
    const saved: unknown = JSON.parse(raw)
    if (typeof saved !== 'object' || saved === null) return
    const record = saved as Record<string, unknown>
    if (isPalette(record.palette)) palette.value = record.palette
    if (isMode(record.mode)) mode.value = record.mode
    if (record.motion === 'reduce') reduceMotion.value = true
    else if (record.motion === 'full') reduceMotion.value = false
  } catch {
    // 存储不可读时沿用默认外观。
  }
}

function savePreference(): void {
  try {
    storageFailed.value = false
    localStorage.setItem(STORAGE_KEY, JSON.stringify({
      palette: palette.value,
      mode: mode.value,
      motion: reduceMotion.value ? 'reduce' : 'full',
    }))
  } catch {
    storageFailed.value = true
  }
}

function applyAppearance(): void {
  const root = document.documentElement
  root.dataset.palette = palette.value
  root.dataset.mode = mode.value === 'system' ? (systemDark.value ? 'dark' : 'light') : mode.value
  root.dataset.motion = reduceMotion.value ? 'reduce' : 'full'
}

function handleSystemThemeChange(event: MediaQueryListEvent): void {
  systemDark.value = event.matches
  applyAppearance()
}

function openDialog(): void {
  if (dialog.value && !dialog.value.open) dialog.value.showModal()
}

onMounted(() => {
  readPreference()
  if (typeof window.matchMedia === 'function') {
    media = window.matchMedia('(prefers-color-scheme: dark)')
    systemDark.value = media.matches
    media.addEventListener('change', handleSystemThemeChange)
  }
  applyAppearance()
})

onBeforeUnmount(() => {
  media?.removeEventListener('change', handleSystemThemeChange)
  media = null
})

watch([palette, mode, reduceMotion], () => {
  applyAppearance()
  savePreference()
})
</script>

<template>
  <button type="button" class="command-button" aria-haspopup="dialog" @click="openDialog">
    <span class="symbol" aria-hidden="true">&#xE790;</span>外观
  </button>
  <Teleport to="body">
    <dialog ref="dialog" class="confirmation-dialog appearance-dialog" aria-labelledby="appearance-title">
      <header class="dialog__header">
        <h2 id="appearance-title">外观</h2>
        <button type="button" class="button" @click="dialog?.close()">关闭</button>
      </header>
      <div class="dialog__body appearance-body">
        <fieldset class="appearance-group">
          <legend>配色</legend>
          <div class="appearance-options appearance-options--palette">
            <label v-for="option in paletteOptions" :key="option.value" class="appearance-option">
              <input v-model="palette" type="radio" name="appearance-palette" :value="option.value" />
              <span class="appearance-swatch" :class="`appearance-swatch--${option.value}`" aria-hidden="true"></span>
              <span>{{ option.label }}</span>
            </label>
          </div>
        </fieldset>
        <fieldset class="appearance-group">
          <legend>明暗</legend>
          <div class="appearance-options">
            <label v-for="option in modeOptions" :key="option.value" class="appearance-option">
              <input v-model="mode" type="radio" name="appearance-mode" :value="option.value" />
              <span>{{ option.label }}</span>
            </label>
          </div>
        </fieldset>
        <label class="appearance-option appearance-motion">
          <input v-model="reduceMotion" type="checkbox" />
          <span>减少动效</span>
        </label>
        <p v-if="storageFailed" role="alert">本机存储不可用，外观仅在本次运行中生效。</p>
        <p v-else class="appearance-hint">外观设置保存在本机，重新打开后自动恢复。</p>
      </div>
    </dialog>
  </Teleport>
</template>

<style scoped>
.appearance-dialog {
  width: min(26rem, calc(100% - 2rem));
}

.appearance-body {
  display: grid;
  gap: 14px;
}

.appearance-group {
  display: grid;
  gap: 8px;
  margin: 0;
  padding: 0;
  border: 0;
}

.appearance-group legend {
  margin-bottom: 7px;
  padding: 0;
  color: var(--muted);
  font-size: 13px;
}

.appearance-options {
  display: flex;
  flex-wrap: wrap;
  gap: 8px 14px;
}

.appearance-option {
  display: inline-flex;
  align-items: center;
  gap: 6px;
  min-height: 30px;
  cursor: pointer;
}

.appearance-option input {
  margin: 0;
}

.appearance-swatch {
  flex: none;
  width: 16px;
  height: 16px;
  border: 1px solid rgb(0 0 0 / 18%);
  border-radius: 50%;
}

.appearance-swatch--blue { background: #23527b; }
.appearance-swatch--red { background: #963b30; }
.appearance-swatch--apricot { background: #884716; }
.appearance-swatch--gray { background: #414853; }
.appearance-swatch--violet { background: #634690; }

.appearance-motion {
  min-height: 26px;
}

.appearance-hint {
  margin: 0;
  color: var(--muted);
  font-size: 12px;
}

@media (max-width: 420px) {
  .appearance-options--palette {
    display: grid;
    grid-template-columns: repeat(auto-fill, minmax(5.2rem, 1fr));
    gap: 6px 10px;
  }
}
</style>
