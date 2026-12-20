<script setup lang="ts">
import { computed, nextTick, ref, watch } from 'vue'
import FileContextMenu from './FileContextMenu.vue'
import NavIcon from './NavIcon.vue'
import {
  foldersInTreeOrder,
  type EntrySummary,
  type KnowledgeFolder,
  type KnowledgeSource,
  type Organization,
  type OrganizationView,
} from './workspace'

const props = defineProps<{
  entries: EntrySummary[]
  organization: Organization
  folders: KnowledgeFolder[]
  activeFolder: string
  organizationView: OrganizationView
  dropFolderId: string
  ready: boolean
  busy: boolean
  trashCount: number
  sources: KnowledgeSource[]
  activeSource: string
}>()

const emit = defineEmits<{
  category: [value: string]
  folder: [value: string]
  createFolder: [name: string, parentId: string | null]
  organization: [value: OrganizationView]
  addMaterial: []
  newNote: []
  organize: []
  trash: []
  ask: []
  tag: [value: string]
  source: [value: string]
  sources: []
  renameFolder: [folder: KnowledgeFolder]
  moveFolder: [id: string, parentId: string | null]
  dissolveFolder: [folder: KnowledgeFolder]
  deleteFolder: [folder: KnowledgeFolder]
}>()

const categorySearch = ref('')
const newFolderOpen = ref(false)
const newFolderName = ref('')
const folderSettingsOpen = ref(false)
const folderParentId = ref('')
const folderMenu = ref<{ folder: KnowledgeFolder; x: number; y: number; trigger: HTMLElement } | null>(null)
const folderMenuItems = [
  { id: 'rename', label: '重命名…', icon: 'pen' },
  { id: 'dissolve', label: '解散文件夹…', icon: 'folder' },
  { id: 'delete', label: '删除文件夹…', icon: 'trash', danger: true, separatorBefore: true },
]

const stateFor = (entry: EntrySummary) => props.organization.entries[entry.id]

const folderRows = computed(() => {
  const query = categorySearch.value.trim().toLocaleLowerCase('zh-CN')
  if (!query) return props.folders
  const visible = new Set(
    props.folders
      .filter(folder => folder.name.toLocaleLowerCase('zh-CN').includes(query))
      .map(folder => folder.id),
  )
  for (const folder of props.folders) {
    if (!visible.has(folder.id)) continue
    let parent = folder.parent_id
    while (parent) {
      visible.add(parent)
      parent = props.folders.find(candidate => candidate.id === parent)?.parent_id ?? null
    }
  }
  return foldersInTreeOrder(props.folders.filter(folder => visible.has(folder.id)))
})

const activeFolderRecord = computed(() =>
  props.folders.find(folder => folder.id === props.activeFolder) ?? null,
)
function isInsideActiveFolder(folder: KnowledgeFolder): boolean {
  const active = activeFolderRecord.value
  if (!active) return false
  let parent = folder.parent_id
  for (let depth = 0; parent && depth < 32; depth += 1) {
    if (parent === active.id) return true
    parent = props.folders.find(candidate => candidate.id === parent)?.parent_id ?? null
  }
  return false
}
const newFolderParent = computed(() => {
  if (!props.activeFolder) return null
  return props.folders.find(folder => folder.id === props.activeFolder)?.id ?? null
})

watch(() => props.activeFolder, () => {
  folderParentId.value = activeFolderRecord.value?.parent_id ?? ''
  folderSettingsOpen.value = false
})

function openFolderMenu(event: MouseEvent | KeyboardEvent, folder: KnowledgeFolder): void {
  if (event instanceof KeyboardEvent && event.key !== 'ContextMenu' && event.key !== 'Apps'
    && !(event.shiftKey && event.key === 'F10')) return
  event.preventDefault()
  event.stopPropagation()
  if (props.busy || !props.ready || !(event.currentTarget instanceof HTMLElement)) return
  const trigger = event.currentTarget
  const rect = trigger.getBoundingClientRect()
  folderMenu.value = {
    folder,
    trigger,
    x: event instanceof MouseEvent ? event.clientX : rect.right - 24,
    y: event instanceof MouseEvent ? event.clientY : rect.bottom,
  }
}

function closeFolderMenu(restoreFocus: boolean): void {
  const trigger = folderMenu.value?.trigger
  folderMenu.value = null
  if (restoreFocus) void nextTick(() => trigger?.focus({ preventScroll: true }))
}

function runFolderAction(action: string): void {
  const folder = folderMenu.value?.folder
  if (!folder) return
  closeFolderMenu(true)
  if (action === 'rename') emit('renameFolder', folder)
  if (action === 'dissolve') emit('dissolveFolder', folder)
  if (action === 'delete') emit('deleteFolder', folder)
}

function moveActiveFolder(): void {
  if (!activeFolderRecord.value) return
  emit('moveFolder', activeFolderRecord.value.id, folderParentId.value || null)
}

function submitFolder(): void {
  const name = newFolderName.value.trim()
  if (!name) return
  emit('createFolder', name, newFolderParent.value)
  newFolderName.value = ''
  newFolderOpen.value = false
}

const tags = computed(() => {
  const counts = new Map<string, number>()
  for (const entry of props.entries) {
    for (const tag of entry.tags) counts.set(tag, (counts.get(tag) ?? 0) + 1)
  }
  return [...counts.entries()]
    .sort((left, right) => right[1] - left[1] || left[0].localeCompare(right[0], 'zh-CN'))
    .slice(0, 10)
}
)
</script>

<template>
  <aside class="knowledge-collections" aria-label="知识库资料文件夹">
    <header class="knowledge-collections__header">
      <div>
        <h1>知识库</h1>
      </div>
      <button type="button" class="collection-add-button" :disabled="!ready || busy" @click="emit('addMaterial')">
        <NavIcon name="import" />添加资料
      </button>
    </header>

    <label class="collection-filter">
      <NavIcon name="search" />
      <input v-model="categorySearch" type="search" aria-label="筛选资料文件夹" placeholder="筛选资料文件夹" />
    </label>

    <nav class="collection-block" aria-label="知识库视图">
      <button
        type="button"
        :aria-pressed="organizationView === 'active' && !activeFolder && !activeSource"
        @click="emit('organization', 'active'); emit('folder', ''); emit('source', '')"
      >
        <NavIcon name="note" />
        <span>全部资料</span>
        <small>{{ entries.length }}</small>
      </button>
      <button type="button" :aria-pressed="organizationView === 'favorite'" @click="emit('organization', 'favorite'); emit('folder', ''); emit('source', '')">
        <NavIcon name="star" />
        <span>收藏</span>
        <small>{{ entries.filter(entry => stateFor(entry)?.favorite).length }}</small>
      </button>
      <button type="button" :aria-pressed="organizationView === 'private'" @click="emit('organization', 'private'); emit('folder', ''); emit('source', '')">
        <NavIcon name="shield" />
        <span>私密</span>
        <small>{{ entries.filter(entry => entry.private).length }}</small>
      </button>
    </nav>

    <section class="collection-block">
      <header>
        <h2>资料文件夹</h2>
        <button type="button" aria-label="新建资料文件夹" :disabled="!ready || busy" @click="newFolderOpen = !newFolderOpen">
          <NavIcon name="folder" />
        </button>
      </header>
      <form v-if="newFolderOpen" class="collection-new-folder" @submit.prevent="submitFolder">
        <input
          v-model="newFolderName"
          type="text"
          maxlength="100"
          :placeholder="newFolderParent ? '在所选文件夹中新建' : '新建根级文件夹'"
          aria-label="资料文件夹名称"
          autofocus
        />
        <button type="submit" class="command-button" :disabled="busy || !newFolderName.trim()">创建</button>
      </form>
      <button
        v-for="folder in folderRows"
        :key="folder.id"
        type="button"
        :aria-pressed="activeFolder === folder.id"
        aria-haspopup="menu"
        aria-keyshortcuts="Shift+F10"
        :data-knowledge-folder="folder.id"
        :class="{ 'collection-folder--drop': dropFolderId === folder.id }"
        :style="{ paddingInlineStart: `${10 + folder.depth * 14}px` }"
        @click="emit('organization', 'active'); emit('folder', folder.id); emit('source', '')"
        @contextmenu="openFolderMenu($event, folder)"
        @keydown="openFolderMenu($event, folder)"
      >
        <NavIcon name="folder" />
        <span>{{ folder.name }}</span>
        <small>{{ folder.total_count }}</small>
      </button>
      <p v-if="!folderRows.length" class="collection-empty">{{ folders.length ? '没有匹配的资料文件夹' : '还没有资料文件夹' }}</p>
      <button
        v-if="activeFolderRecord"
        type="button"
        class="collection-folder-manage"
        :aria-expanded="folderSettingsOpen"
        @click="folderSettingsOpen = !folderSettingsOpen"
      >
        <NavIcon name="settings" />
        <span>移动当前文件夹</span>
      </button>
      <div v-if="folderSettingsOpen && activeFolderRecord" class="collection-folder-settings">
        <label>
          <span>父文件夹</span>
          <select v-model="folderParentId" :disabled="busy">
            <option value="">根级</option>
            <option
              v-for="folder in folders"
              :key="folder.id"
              :value="folder.id"
              :disabled="folder.id === activeFolderRecord.id || isInsideActiveFolder(folder)"
            >{{ '　'.repeat(folder.depth) }}{{ folder.name }}</option>
          </select>
        </label>
        <button type="button" class="command-button" :disabled="busy" @click="moveActiveFolder">移动</button>
      </div>
      <FileContextMenu
        v-if="folderMenu"
        :key="`${folderMenu.folder.id}-${folderMenu.x}-${folderMenu.y}`"
        :x="folderMenu.x"
        :y="folderMenu.y"
        label="资料文件夹操作"
        :title="folderMenu.folder.name"
        :items="folderMenuItems"
        @select="runFolderAction"
        @close="closeFolderMenu"
      />
    </section>

    <section v-if="tags.length" class="collection-block collection-tags">
      <header><h2>标签</h2></header>
      <div>
        <button v-for="[tag, amount] in tags" :key="tag" type="button" :title="`${tag} · ${amount} 项`" @click="emit('tag', tag)">
          # {{ tag }}
        </button>
      </div>
    </section>

    <section class="collection-block collection-sources">
      <header>
        <h2>资料源</h2>
        <button type="button" aria-label="管理关联目录" :disabled="!ready || busy" @click="emit('sources')">
          <NavIcon name="settings" />
        </button>
      </header>
      <button
        v-for="source in sources"
        :key="source.id"
        type="button"
        :aria-pressed="activeSource === source.id"
        @click="emit('source', activeSource === source.id ? '' : source.id)"
      >
        <NavIcon name="folder" />
        <span>{{ source.name }}</span>
        <small>{{ source.item_count }}</small>
      </button>
      <button v-if="!sources.length" type="button" @click="emit('sources')">
        <NavIcon name="folder" />
        <span>关联已有目录</span>
        <small>0</small>
      </button>
    </section>

    <div class="collection-vignette">
      <img src="./art/lake.webp" alt="" />
      <span><strong>私人文库</strong><small>自己读过、想过、留下来的</small></span>
    </div>

    <footer class="knowledge-collections__footer">
      <button type="button" :disabled="!ready || busy" @click="emit('newNote')"><NavIcon name="pen" />新建笔记</button>
      <button type="button" @click="emit('ask')"><NavIcon name="search" />在资料中提问</button>
      <button type="button" @click="emit('trash')"><NavIcon name="trash" />回收站 <small>{{ trashCount }}</small></button>
    </footer>
  </aside>
</template>
