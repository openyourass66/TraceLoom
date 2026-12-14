<script setup lang="ts">
import { nextTick, onBeforeUnmount, onMounted, ref, useId } from 'vue'
import NavIcon from './NavIcon.vue'

interface FileContextMenuItem {
  id: string
  label: string
  icon?: string
  disabled?: boolean
  danger?: boolean
  separatorBefore?: boolean
}

const props = defineProps<{
  x: number
  y: number
  label: string
  title: string
  meta?: string
  items: ReadonlyArray<FileContextMenuItem>
}>()

const emit = defineEmits<{
  select: [id: string]
  close: [restoreFocus: boolean]
}>()

const panel = ref<HTMLElement | null>(null)
const menu = ref<HTMLElement | null>(null)
const menuId = `file-context-menu-${useId()}`
const left = ref(props.x)
const top = ref(props.y)
const positioned = ref(false)
let closing = false

function enabledItems(): HTMLButtonElement[] {
  return Array.from(
    panel.value?.querySelectorAll<HTMLButtonElement>('.file-context-menu__item:not(:disabled)') ?? [],
  )
}

function focusEdge(edge: 'first' | 'last'): void {
  const items = enabledItems()
  if (!items.length) {
    menu.value?.focus({ preventScroll: true })
    return
  }
  const target = edge === 'first' ? items[0] : items[items.length - 1]
  target.focus({ preventScroll: true })
}

function moveFocus(delta: 1 | -1): void {
  const items = enabledItems()
  if (!items.length) return
  const index = items.indexOf(document.activeElement as HTMLButtonElement)
  const next = index === -1
    ? (delta === 1 ? 0 : items.length - 1)
    : (index + delta + items.length) % items.length
  items[next]?.focus({ preventScroll: true })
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

function choose(item: FileContextMenuItem): void {
  if (item.disabled) return
  emit('select', item.id)
}

// 面板靠近窗口边缘时向内侧收拢，保证菜单项始终完整可点。
function place(): void {
  const element = panel.value
  if (!element) return
  const margin = 8
  const viewportWidth = document.documentElement.clientWidth || window.innerWidth
  const viewportHeight = document.documentElement.clientHeight || window.innerHeight
  const width = element.offsetWidth
  const height = element.offsetHeight
  left.value = Math.min(
    Math.max(props.x, margin),
    Math.max(margin, viewportWidth - margin - width),
  )
  top.value = Math.min(
    Math.max(props.y, margin),
    Math.max(margin, viewportHeight - margin - height),
  )
  positioned.value = true
}

function close(restoreFocus: boolean): void {
  if (closing) return
  closing = true
  emit('close', restoreFocus)
}

function onDocumentPointerDown(event: PointerEvent): void {
  const target = event.target
  if (target instanceof Node && panel.value?.contains(target)) return
  close(false)
}

// 菜单打开时 Escape 和 Tab 只关闭菜单，不触发工作区的全局键盘动作。
function onWindowKeydown(event: KeyboardEvent): void {
  if (event.key !== 'Escape' && event.key !== 'Tab') return
  event.preventDefault()
  event.stopPropagation()
  close(true)
}

function onWindowBlur(): void {
  close(false)
}

function onWindowResize(): void {
  close(false)
}

function onWindowScroll(event: Event): void {
  const target = event.target
  if (target instanceof Node && panel.value?.contains(target)) return
  close(false)
}

onMounted(() => {
  place()
  focusEdge('first')
  document.addEventListener('pointerdown', onDocumentPointerDown, true)
  window.addEventListener('keydown', onWindowKeydown, true)
  window.addEventListener('blur', onWindowBlur)
  window.addEventListener('resize', onWindowResize)
  window.addEventListener('scroll', onWindowScroll, true)
  void nextTick(() => focusEdge('first'))
})

onBeforeUnmount(() => {
  document.removeEventListener('pointerdown', onDocumentPointerDown, true)
  window.removeEventListener('keydown', onWindowKeydown, true)
  window.removeEventListener('blur', onWindowBlur)
  window.removeEventListener('resize', onWindowResize)
  window.removeEventListener('scroll', onWindowScroll, true)
})
</script>

<template>
  <Teleport to="body">
    <div
      ref="panel"
      class="file-context-menu"
      :style="{
        left: `${left}px`,
        top: `${top}px`,
        visibility: positioned ? 'visible' : 'hidden',
      }"
    >
      <header class="file-context-menu__header" aria-hidden="true">
        <span v-if="meta" class="file-context-menu__meta">{{ meta }}</span>
        <strong class="file-context-menu__title" :title="title">{{ title }}</strong>
      </header>
      <div
        :id="menuId"
        ref="menu"
        class="file-context-menu__list"
        role="menu"
        :aria-label="label"
        tabindex="-1"
        @keydown="onMenuKeydown"
      >
        <template v-for="item in items" :key="item.id">
          <div
            v-if="item.separatorBefore"
            class="file-context-menu__separator"
            role="separator"
            aria-hidden="true"
          ></div>
          <button
            type="button"
            class="file-context-menu__item"
            :class="{ 'file-context-menu__item--danger': item.danger }"
            role="menuitem"
            :disabled="item.disabled"
            :aria-disabled="item.disabled ? 'true' : undefined"
            tabindex="-1"
            @click="choose(item)"
          >
            <NavIcon v-if="item.icon" :name="item.icon" />
            <span class="file-context-menu__item-label">{{ item.label }}</span>
          </button>
        </template>
      </div>
    </div>
  </Teleport>
</template>

<style scoped>
.file-context-menu {
  position: fixed;
  z-index: 1200;
  width: min(240px, calc(100vw - 16px));
  max-height: calc(100vh - 16px);
  max-height: calc(100dvh - 16px);
  padding: 5px;
  overflow-y: auto;
  overscroll-behavior: contain;
  border: 1px solid color-mix(in srgb, var(--line-strong) 74%, transparent);
  border-radius: 12px;
  background: var(--paper);
  color: var(--text);
  box-shadow:
    var(--shadow-md),
    0 2px 6px rgb(40 34 25 / 7%);
  animation: file-context-menu-in 140ms cubic-bezier(.2, .8, .2, 1) both;
}

.file-context-menu__header {
  display: grid;
  gap: 2px;
  min-width: 0;
  padding: 8px 9px 9px;
  border-bottom: 1px solid var(--line);
}

.file-context-menu__meta {
  color: var(--faint);
  font-size: 10px;
  font-weight: 650;
  letter-spacing: .08em;
  line-height: 1.3;
}

.file-context-menu__title {
  overflow: hidden;
  color: var(--text);
  font: 600 13px/1.45 var(--serif);
  text-overflow: ellipsis;
  white-space: nowrap;
}

.file-context-menu__list {
  padding-top: 4px;
  outline: none;
}

.file-context-menu__item {
  display: grid;
  grid-template-columns: 16px minmax(0, 1fr);
  align-items: center;
  gap: 9px;
  width: 100%;
  min-height: 34px;
  padding: 6px 9px;
  border: 0;
  border-radius: 8px;
  background: transparent;
  color: var(--text);
  font-size: 12.5px;
  font-weight: 500;
  line-height: 1.45;
  text-align: left;
  transition: background-color 120ms ease, color 120ms ease;
}

.file-context-menu__item :deep(svg) {
  width: 15px;
  height: 15px;
  color: var(--accent);
  opacity: .88;
}

.file-context-menu__item:hover:not(:disabled) {
  background: var(--hover);
}

.file-context-menu__item:focus-visible {
  background: var(--hover);
  outline: 2px solid var(--accent);
  outline-offset: -2px;
}

.file-context-menu__item:disabled {
  opacity: .44;
}

.file-context-menu__item--danger {
  color: var(--error);
}

.file-context-menu__item--danger :deep(svg) {
  color: var(--error);
}

.file-context-menu__item--danger:hover:not(:disabled),
.file-context-menu__item--danger:focus-visible {
  background: color-mix(in srgb, var(--error) 9%, var(--paper));
}

.file-context-menu__item-label {
  min-width: 0;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.file-context-menu__separator {
  height: 1px;
  margin: 5px 7px;
  background: var(--line);
}

@keyframes file-context-menu-in {
  from {
    opacity: 0;
    transform: translateY(-4px) scale(.975);
  }
  to {
    opacity: 1;
    transform: translateY(0) scale(1);
  }
}

@media (prefers-reduced-motion: reduce) {
  .file-context-menu {
    animation: none;
  }
}

:global(:root[data-motion="reduce"]) .file-context-menu {
  animation: none;
}
</style>
