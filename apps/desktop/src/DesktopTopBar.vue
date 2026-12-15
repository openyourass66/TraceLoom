<script setup lang="ts">
import { ref } from 'vue'
import GlobalSearch from './GlobalSearch.vue'
import NavIcon from './NavIcon.vue'
import WindowControls from './WindowControls.vue'
import WorkspaceMenu from './WorkspaceMenu.vue'
import type { EntrySearchResult } from './workspace'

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
  archivedJournal?: number
  archivedNote?: number
}

defineProps<{
  active: 'home' | 'journal' | 'knowledge' | string
  counts: NavCount
  quickItems: ReadonlyArray<MenuItem>
  disabled?: boolean
  searchDisabled?: boolean
  listToggle?: boolean
  listOpen?: boolean
}>()

const emit = defineEmits<{
  home: []
  journal: []
  knowledge: []
  openSearch: [entry: EntrySearchResult]
  searchAll: [query: string]
  ask: [query: string]
  quick: [id: string]
  settings: []
  list: []
}>()

const search = ref<InstanceType<typeof GlobalSearch> | null>(null)

defineExpose({
  clearSearch: (blur = false) => search.value?.clearSearch(blur),
})

// 顶栏只显示活动内容数，归档数在悬浮说明里单独交代，避免出现两个口径。
function navTitle(active: number, archived: number): string {
  return archived > 0 ? `活动 ${active}，归档 ${archived}` : `活动 ${active}`
}
</script>

<template>
  <header class="desktop-topbar" aria-label="知迹主导航" data-tauri-drag-region>
    <div class="topbar-left" data-tauri-drag-region>
      <div class="topbar-leading">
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
        <button
          v-if="listToggle"
          type="button"
          class="list-toggle"
          :disabled="disabled"
          :aria-label="listOpen ? '关闭条目列表' : '打开条目列表'"
          :title="listOpen ? '关闭条目列表' : '打开条目列表'"
          :aria-expanded="listOpen"
          @click="emit('list')"
        >
          <NavIcon name="panel" />
        </button>
      </div>

      <nav class="content-navigation" aria-label="内容空间">
        <button
          type="button"
          :aria-current="active === 'journal' ? 'page' : undefined"
          :title="navTitle(counts.journal, counts.archivedJournal ?? 0)"
          :aria-label="`日记，${navTitle(counts.journal, counts.archivedJournal ?? 0)}`"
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
          :title="navTitle(counts.knowledge, counts.archivedNote ?? 0)"
          :aria-label="`知识库，${navTitle(counts.knowledge, counts.archivedNote ?? 0)}`"
          :disabled="disabled"
          @click="emit('knowledge')"
        >
          <NavIcon name="note" />
          <span>知识库</span>
          <small>{{ counts.knowledge }}</small>
        </button>
      </nav>
    </div>

    <GlobalSearch
      ref="search"
      :ready="!searchDisabled"
      :disabled="disabled || searchDisabled"
      @open="emit('openSearch', $event)"
      @search="emit('searchAll', $event)"
      @ask="emit('ask', $event)"
    />

    <div class="topbar-right" data-tauri-drag-region>
      <div class="desktop-topbar__actions">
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
      <WindowControls />
    </div>
  </header>
</template>
