<script setup lang="ts">
import AppearanceMenu from './AppearanceMenu.vue'
import NavIcon from './NavIcon.vue'
import WorkspaceMenu from './WorkspaceMenu.vue'

interface MenuItem {
  id: string
  label: string
  shortcut?: string
  disabled?: boolean
  separatorBefore?: boolean
}

interface NavCount {
  journal: number
  knowledge: number
}

defineProps<{
  active: 'home' | 'journal' | 'knowledge' | string
  counts: NavCount
  quickItems: ReadonlyArray<MenuItem>
  disabled?: boolean
  searchDisabled?: boolean
}>()

const emit = defineEmits<{
  home: []
  journal: []
  knowledge: []
  search: []
  quick: [id: string]
  settings: []
}>()
</script>

<template>
  <header class="desktop-topbar" aria-label="知迹主导航">
    <button
      type="button"
      class="brand-entry"
      aria-label="返回知迹首页"
      :aria-current="active === 'home' ? 'page' : undefined"
      @click="emit('home')"
    >
      <span class="brand-entry__stamp" aria-hidden="true"><NavIcon name="mountain" /></span>
      <span class="brand-entry__copy">
        <strong>知迹</strong>
        <small>把日子与所知放在一起</small>
      </span>
    </button>

    <nav class="content-navigation" aria-label="内容空间">
      <button
        type="button"
        :aria-current="active === 'journal' ? 'page' : undefined"
        :disabled="disabled"
        @click="emit('journal')"
      >
        <NavIcon name="journal" />
        <span>日记</span>
        <small>{{ counts.journal }}</small>
      </button>
      <button
        type="button"
        :aria-current="active === 'knowledge' ? 'page' : undefined"
        :disabled="disabled"
        @click="emit('knowledge')"
      >
        <NavIcon name="note" />
        <span>知识库</span>
        <small>{{ counts.knowledge }}</small>
      </button>
    </nav>

    <button
      type="button"
      class="assistant-command"
      :disabled="disabled || searchDisabled"
      aria-keyshortcuts="Control+K"
      aria-haspopup="dialog"
      @click="emit('search')"
    >
      <NavIcon name="search" />
      <span>搜索日记和资料，或直接问知迹</span>
      <kbd>Ctrl K</kbd>
    </button>

    <div class="desktop-topbar__actions">
      <AppearanceMenu />
      <WorkspaceMenu
        class="quick-create"
        label="记一笔"
        :items="quickItems"
        @select="emit('quick', $event)"
      />
      <button
        type="button"
        class="settings-entry"
        aria-label="设置"
        title="设置"
        :disabled="disabled"
        @click="emit('settings')"
      >
        <NavIcon name="settings" />
      </button>
    </div>
  </header>
</template>
