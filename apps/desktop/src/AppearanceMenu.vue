<script setup lang="ts">
import { nextTick, onBeforeUnmount, onMounted, ref, watch } from 'vue'
import NavIcon from './NavIcon.vue'

type Palette = 'dai' | 'red' | 'apricot' | 'violet'
type Mode = 'system' | 'light' | 'dark'

interface StoredAppearance {
  palette?: unknown
  mode?: unknown
  motion?: unknown
}

const STORAGE_KEY = 'zhiji.appearance'
const palettes: ReadonlyArray<{ value: Palette; label: string; swatch: string }> = [
  { value: 'dai', label: '青黛', swatch: '#315d61' },
  { value: 'red', label: '朱砂', swatch: '#8f4b42' },
  { value: 'apricot', label: '暖杏', swatch: '#8a5b2f' },
  { value: 'violet', label: '雾紫', swatch: '#5d5378' },
]
const modes: ReadonlyArray<{ value: Mode; label: string }> = [
  { value: 'system', label: '跟随系统' },
  { value: 'light', label: '浅色' },
  { value: 'dark', label: '深色' },
]

const root = ref<HTMLElement | null>(null)
const trigger = ref<HTMLButtonElement | null>(null)
const menu = ref<HTMLElement | null>(null)
const open = ref(false)
const palette = ref<Palette>('dai')
const mode = ref<Mode>('system')
const reduceMotion = ref(false)
const systemDark = ref(false)
const storageFailed = ref(false)
let media: MediaQueryList | null = null
let syncingExternal = false

function isPalette(value: unknown): value is Palette {
  return palettes.some(option => option.value === value)
}

function isMode(value: unknown): value is Mode {
  return modes.some(option => option.value === value)
}

function normalizePalette(value: unknown): Palette | null {
  if (isPalette(value)) return value
  if (value === 'blue') return 'dai'
  if (value === 'gray') return 'violet'
  return null
}

function readPreference(): void {
  try {
    const raw = localStorage.getItem(STORAGE_KEY)
    if (!raw) return
    const saved = JSON.parse(raw) as StoredAppearance
    const storedPalette = normalizePalette(saved.palette)
    if (storedPalette) palette.value = storedPalette
    if (isMode(saved.mode)) mode.value = saved.mode
    if (saved.motion === 'reduce') reduceMotion.value = true
    else if (saved.motion === 'full') reduceMotion.value = false
  } catch {
    // An unreadable preference falls back to the documented default.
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
  const element = document.documentElement
  element.dataset.palette = palette.value
  element.dataset.mode = mode.value === 'system' ? (systemDark.value ? 'dark' : 'light') : mode.value
  element.dataset.motion = reduceMotion.value ? 'reduce' : 'full'
}

function handleSystemThemeChange(event: MediaQueryListEvent): void {
  systemDark.value = event.matches
  applyAppearance()
}

function closeMenu(restoreFocus = false): void {
  if (!open.value) return
  open.value = false
  if (restoreFocus) trigger.value?.focus()
}

function toggleMenu(): void {
  open.value = !open.value
  if (open.value) {
    void nextTick(() => menu.value?.querySelector<HTMLButtonElement>('button:not(:disabled)')?.focus())
  }
}

function onDocumentPointerDown(event: PointerEvent): void {
  if (!open.value) return
  const target = event.target as Node | null
  if (target && root.value?.contains(target)) return
  closeMenu()
}

function onWindowBlur(): void {
  closeMenu()
}

function onRootKeydown(event: KeyboardEvent): void {
  if (event.key !== 'Escape' || !open.value) return
  event.preventDefault()
  event.stopPropagation()
  closeMenu(true)
}

const currentModeLabel = () => modes.find(option => option.value === mode.value)?.label ?? '跟随系统'
const currentPaletteLabel = () => palettes.find(option => option.value === palette.value)?.label ?? '青黛'

watch([palette, mode, reduceMotion], () => {
  applyAppearance()
  if (syncingExternal) return
  savePreference()
  window.dispatchEvent(new Event('zhiji:appearance-changed'))
})

function onAppearanceChanged(): void {
  syncingExternal = true
  readPreference()
  applyAppearance()
  void nextTick(() => {
    syncingExternal = false
  })
}

watch(open, isOpen => {
  if (isOpen) {
    document.addEventListener('pointerdown', onDocumentPointerDown, true)
    window.addEventListener('blur', onWindowBlur)
  } else {
    document.removeEventListener('pointerdown', onDocumentPointerDown, true)
    window.removeEventListener('blur', onWindowBlur)
  }
})

onMounted(() => {
  syncingExternal = true
  readPreference()
  if (typeof window.matchMedia === 'function') {
    media = window.matchMedia('(prefers-color-scheme: dark)')
    systemDark.value = media.matches
    media.addEventListener('change', handleSystemThemeChange)
  }
  applyAppearance()
  void nextTick(() => {
    syncingExternal = false
  })
  window.addEventListener('zhiji:appearance-changed', onAppearanceChanged)
})

onBeforeUnmount(() => {
  document.removeEventListener('pointerdown', onDocumentPointerDown, true)
  window.removeEventListener('blur', onWindowBlur)
  window.removeEventListener('zhiji:appearance-changed', onAppearanceChanged)
  media?.removeEventListener('change', handleSystemThemeChange)
})
</script>

<template>
  <div ref="root" class="appearance-menu" @keydown="onRootKeydown">
    <button
      ref="trigger"
      type="button"
      class="shell-theme-trigger"
      aria-haspopup="dialog"
      :aria-expanded="open"
      :aria-label="`外观，当前${currentPaletteLabel()}${currentModeLabel()}`"
      @click="toggleMenu"
    >
      <span class="shell-theme-trigger__swatches" aria-hidden="true"><i></i><i></i></span>
      <span class="shell-theme-trigger__label">{{ currentPaletteLabel() }} · {{ mode === 'dark' ? '深色' : mode === 'light' ? '浅色' : currentModeLabel() }}</span>
      <NavIcon name="chevron-down" />
    </button>

    <div
      v-if="open"
      ref="menu"
      class="appearance-menu__panel"
      role="dialog"
      aria-label="外观设置"
    >
      <section>
        <p class="appearance-menu__label">明暗</p>
        <div class="appearance-menu__modes">
          <button
            v-for="option in modes"
            :key="option.value"
            type="button"
            :aria-pressed="mode === option.value"
            @click="mode = option.value"
          >
            <NavIcon :name="option.value === 'dark' ? 'moon' : option.value === 'light' ? 'sun' : 'monitor'" />
            {{ option.label }}
          </button>
        </div>
      </section>
      <section>
        <p class="appearance-menu__label">主题色</p>
        <div class="appearance-menu__palettes">
          <button
            v-for="option in palettes"
            :key="option.value"
            type="button"
            :aria-pressed="palette === option.value"
            @click="palette = option.value"
          >
            <i :style="{ '--swatch': option.swatch }" aria-hidden="true"></i>
            <span>{{ option.label }}</span>
          </button>
        </div>
      </section>
      <section class="appearance-menu__footer">
        <label>
          <input v-model="reduceMotion" type="checkbox" />
          <span>减少动效</span>
        </label>
        <p v-if="storageFailed" role="alert">本机设置存储不可用，本次运行中仍会生效。</p>
        <p v-else>设置保存在本机，重新打开后恢复。</p>
      </section>
    </div>
  </div>
</template>
