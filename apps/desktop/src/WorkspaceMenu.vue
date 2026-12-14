<script setup lang="ts">
import { nextTick, onBeforeUnmount, ref, useId, watch } from 'vue'

interface MenuItem {
  id: string
  label: string
  shortcut?: string
  disabled?: boolean
  danger?: boolean
  separatorBefore?: boolean
}

const props = defineProps<{
  label: string
  items: ReadonlyArray<MenuItem>
}>()

const emit = defineEmits<{
  select: [id: string]
}>()

const menuId = `workspace-menu-${useId()}`
const root = ref<HTMLElement | null>(null)
const trigger = ref<HTMLButtonElement | null>(null)
const menu = ref<HTMLElement | null>(null)
const open = ref(false)

defineExpose({ focusTrigger: () => trigger.value?.focus() })

function enabledItems(): HTMLButtonElement[] {
  const element = menu.value
  if (!element) {
    return []
  }
  return Array.from(
    element.querySelectorAll<HTMLButtonElement>('[role="menuitem"]'),
  ).filter((item) => !item.disabled)
}

function focusEdge(edge: 'first' | 'last'): void {
  const items = enabledItems()
  if (items.length === 0) {
    menu.value?.focus()
    return
  }
  const target = edge === 'first' ? items[0] : items[items.length - 1]
  target?.focus()
}

function openMenu(edge: 'first' | 'last'): void {
  open.value = true
  void nextTick(() => {
    positionMenu()
    focusEdge(edge)
  })
}

// 菜单默认从触发按钮左边缘展开；靠近窗口右缘时把面板收回可视范围，窄窗口也能完整操作。
function positionMenu(): void {
  const panel = menu.value
  const rootElement = root.value
  if (!panel || !rootElement) return
  panel.style.left = ''
  const margin = 8
  const viewportWidth = document.documentElement.clientWidth || window.innerWidth
  const panelRect = panel.getBoundingClientRect()
  const maxLeft = Math.max(margin, viewportWidth - margin - panelRect.width)
  const left = Math.min(Math.max(panelRect.left, margin), maxLeft)
  panel.style.left = `${left - rootElement.getBoundingClientRect().left}px`
}

function closeMenu(restoreFocus: boolean): void {
  if (!open.value) {
    return
  }
  open.value = false
  if (restoreFocus) {
    trigger.value?.focus()
  }
}

function toggleMenu(): void {
  if (open.value) {
    closeMenu(true)
  } else {
    openMenu('first')
  }
}

function moveFocus(delta: 1 | -1): void {
  const items = enabledItems()
  if (items.length === 0) {
    return
  }
  const current = document.activeElement
  const index = items.indexOf(current as HTMLButtonElement)
  const nextIndex =
    index === -1
      ? delta === 1
        ? 0
        : items.length - 1
      : (index + delta + items.length) % items.length
  items[nextIndex]?.focus()
}

function choose(item: MenuItem): void {
  if (item.disabled) {
    return
  }
  closeMenu(true)
  emit('select', item.id)
}

function onTriggerKeydown(event: KeyboardEvent): void {
  switch (event.key) {
    case 'Enter':
    case ' ':
    case 'Spacebar':
      event.preventDefault()
      if (open.value) {
        closeMenu(true)
      } else {
        openMenu('first')
      }
      break
    case 'ArrowDown':
      event.preventDefault()
      openMenu('first')
      break
    case 'ArrowUp':
      event.preventDefault()
      openMenu('last')
      break
  }
}

function onRootKeydown(event: KeyboardEvent): void {
  if (event.key === 'Escape' && open.value) {
    event.preventDefault()
    event.stopPropagation()
    closeMenu(true)
    return
  }
  if (event.key === 'Tab' && open.value) {
    closeMenu(false)
  }
}

function onMenuKeydown(event: KeyboardEvent): void {
  switch (event.key) {
    case 'ArrowDown':
      event.preventDefault()
      moveFocus(1)
      break
    case 'ArrowUp':
      event.preventDefault()
      moveFocus(-1)
      break
    case 'Home':
      event.preventDefault()
      focusEdge('first')
      break
    case 'End':
      event.preventDefault()
      focusEdge('last')
      break
  }
}

function onRootFocusout(event: FocusEvent): void {
  if (!open.value) {
    return
  }
  const next = event.relatedTarget as Node | null
  if (next && root.value?.contains(next)) {
    return
  }
  closeMenu(false)
}

function onDocumentPointerDown(event: PointerEvent): void {
  if (!open.value) {
    return
  }
  const target = event.target as Node | null
  if (target && root.value?.contains(target)) {
    return
  }
  closeMenu(false)
}

function onWindowBlur(): void {
  closeMenu(false)
}

function setOutsideListeners(listening: boolean): void {
  if (listening) {
    document.addEventListener('pointerdown', onDocumentPointerDown, true)
    window.addEventListener('blur', onWindowBlur)
    window.addEventListener('resize', positionMenu)
    return
  }
  document.removeEventListener('pointerdown', onDocumentPointerDown, true)
  window.removeEventListener('blur', onWindowBlur)
  window.removeEventListener('resize', positionMenu)
}

watch(open, (isOpen) => setOutsideListeners(isOpen))

onBeforeUnmount(() => setOutsideListeners(false))
</script>

<template>
  <div
    ref="root"
    class="workspace-menu"
    @keydown="onRootKeydown"
    @focusout="onRootFocusout"
  >
    <button
      ref="trigger"
      type="button"
      class="workspace-menu__trigger"
      aria-haspopup="menu"
      :aria-expanded="open"
      :aria-controls="menuId"
      @click="toggleMenu"
      @keydown="onTriggerKeydown"
    >
      <span class="workspace-menu__label">{{ label }}</span>
      <span class="workspace-menu__arrow" aria-hidden="true"></span>
    </button>

    <div
      v-if="open"
      :id="menuId"
      ref="menu"
      class="workspace-menu__panel"
      role="menu"
      :aria-label="label"
      tabindex="-1"
      @keydown="onMenuKeydown"
    >
      <template v-for="item in items" :key="item.id">
        <div
          v-if="item.separatorBefore"
          class="workspace-menu__separator"
          role="separator"
          aria-hidden="true"
        ></div>
        <button
          type="button"
          class="workspace-menu__item"
          :class="{ 'workspace-menu__item--danger': item.danger }"
          role="menuitem"
          :disabled="item.disabled"
          :aria-disabled="item.disabled ? 'true' : undefined"
          tabindex="-1"
          @click="choose(item)"
        >
          <span class="workspace-menu__item-label">{{ item.label }}</span>
          <span v-if="item.shortcut" class="workspace-menu__shortcut">
            {{ item.shortcut }}
          </span>
        </button>
      </template>
    </div>
  </div>
</template>

<style scoped>
.workspace-menu {
  position: relative;
  display: inline-flex;
  flex: 0 0 auto;
}

.workspace-menu__trigger {
  display: inline-flex;
  align-items: center;
  justify-content: center;
  gap: 0.4rem;
  height: 32px;
  min-height: 32px;
  padding: 0 0.7rem;
  border: 1px solid transparent;
  border-radius: 4px;
  background-color: transparent;
  color: var(--text);
  font-size: 13px;
  line-height: 1;
  white-space: nowrap;
  cursor: pointer;
  user-select: none;
}

.workspace-menu__trigger:hover,
.workspace-menu__trigger[aria-expanded="true"] {
  background-color: var(--hover);
}

.workspace-menu__trigger:focus-visible {
  outline: 2px solid var(--accent);
  outline-offset: 1px;
}

.workspace-menu__label {
  overflow: hidden;
  text-overflow: ellipsis;
}

.workspace-menu__arrow {
  flex: 0 0 auto;
  width: 0.4rem;
  height: 0.4rem;
  border-right: 1.5px solid currentColor;
  border-bottom: 1.5px solid currentColor;
  transform: translateY(-0.12rem) rotate(45deg);
}

.workspace-menu__trigger[aria-expanded="true"] .workspace-menu__arrow {
  transform: translateY(0.12rem) rotate(-135deg);
}

.workspace-menu__panel {
  position: absolute;
  top: calc(100% + 0.3rem);
  left: 0;
  z-index: 1000;
  width: 240px;
  max-width: calc(100vw - 132px);
  max-height: min(22rem, calc(100vh - 4rem));
  padding: 0.25rem;
  overflow-y: auto;
  border: 1px solid var(--line);
  border-radius: 4px;
  background-color: var(--surface);
  box-shadow:
    0 8px 20px rgb(29 44 63 / 14%),
    0 1px 3px rgb(29 44 63 / 10%);
  outline: none;
}

.workspace-menu__item {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 0.75rem;
  width: 100%;
  min-height: 1.85rem;
  padding: 0.28rem 0.5rem;
  border: 0;
  border-radius: 2px;
  background-color: transparent;
  color: var(--text);
  font-size: 13px;
  line-height: 1.4;
  text-align: left;
  cursor: pointer;
}

.workspace-menu__item:hover:not(:disabled),
.workspace-menu__item:focus-visible {
  background-color: var(--hover);
}

.workspace-menu__item:focus-visible {
  outline: 2px solid var(--accent);
  outline-offset: -2px;
}

.workspace-menu__item:disabled {
  color: var(--muted);
  opacity: 0.55;
  cursor: default;
}

.workspace-menu__item--danger {
  color: var(--error);
}

.workspace-menu__item-label {
  min-width: 0;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.workspace-menu__shortcut {
  flex: 0 0 auto;
  color: var(--muted);
  font-size: 12px;
  letter-spacing: 0.02em;
}

.workspace-menu__separator {
  height: 1px;
  margin: 0.25rem 0.35rem;
  background-color: var(--line);
}
</style>
