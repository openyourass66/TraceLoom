<script setup lang="ts">
import { computed, ref, watch } from 'vue'
import NavIcon from './NavIcon.vue'
import type {
  EntrySummary,
  KnowledgeFolder,
  KnowledgeSource,
  Organization,
  OrganizationView,
} from './workspace'

const props = defineProps<{
  entries: EntrySummary[]
  organization: Organization
  folders: KnowledgeFolder[]
  assignments: Record<string, string>
  inboxId: string
  activeFolder: string
  organizationView: OrganizationView
  ready: boolean
  busy: boolean
  pendingOrganization: number | null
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
  autoOrganize: []
  trash: []
  entities: []
  ask: []
  tag: [value: string]
  source: [value: string]
  sources: []
  renameFolder: [id: string, name: string]
  moveFolder: [id: string, parentId: string | null]
  deleteFolder: [id: string, name: string]
}>()

const categorySearch = ref('')
const newFolderOpen = ref(false)
const newFolderName = ref('')
const folderSettingsOpen = ref(false)
const folderName = ref('')
const folderParentId = ref('')

const stateFor = (entry: EntrySummary) => props.organization.entries[entry.id]
const activeEntries = computed(() => props.entries.filter(entry => !stateFor(entry)?.archived))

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
  return props.folders.filter(folder => visible.has(folder.id))
})

const inbox = computed(() => props.folders.find(folder => folder.system_key === 'inbox'))
const activeFolderRecord = computed(() =>
  props.folders.find(folder => folder.id === props.activeFolder) ?? null,
)
const newFolderParent = computed(() => {
  if (!props.activeFolder || props.activeFolder === props.inboxId) return null
  return props.folders.find(folder => folder.id === props.activeFolder)?.id ?? null
})

watch(() => props.activeFolder, () => {
  folderName.value = activeFolderRecord.value?.name ?? ''
  folderParentId.value = activeFolderRecord.value?.parent_id ?? ''
  folderSettingsOpen.value = false
})

function renameActiveFolder(): void {
  if (!activeFolderRecord.value || !folderName.value.trim()) return
  emit('renameFolder', activeFolderRecord.value.id, folderName.value.trim())
}

function moveActiveFolder(): void {
  if (!activeFolderRecord.value) return
  emit('moveFolder', activeFolderRecord.value.id, folderParentId.value || null)
}

function deleteActiveFolder(): void {
  if (!activeFolderRecord.value || activeFolderRecord.value.system_key) return
  emit('deleteFolder', activeFolderRecord.value.id, activeFolderRecord.value.name)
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
  for (const entry of activeEntries.value) {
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
        <p class="kicker">Library</p>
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
        :aria-pressed="organizationView === 'active' && !activeFolder"
        @click="emit('organization', 'active'); emit('folder', ''); emit('source', '')"
      >
        <NavIcon name="note" />
        <span>全部资料</span>
        <small>{{ activeEntries.length }}</small>
      </button>
      <button
        type="button"
        :aria-pressed="activeFolder === inboxId"
        @click="emit('organization', 'active'); emit('folder', inboxId); emit('source', '')"
      >
        <NavIcon name="inbox" />
        <span>收集箱</span>
        <small>{{ inbox?.total_count ?? 0 }}</small>
      </button>
      <button
        type="button"
        @click="emit('autoOrganize')"
      >
        <NavIcon name="auto" />
        <span>待整理</span>
        <small>{{ pendingOrganization ?? '—' }}</small>
      </button>
      <button type="button" :aria-pressed="organizationView === 'favorite'" @click="emit('organization', 'favorite'); emit('folder', ''); emit('source', '')">
        <NavIcon name="star" />
        <span>收藏</span>
        <small>{{ activeEntries.filter(entry => stateFor(entry)?.favorite).length }}</small>
      </button>
      <button type="button" :aria-pressed="organizationView === 'archived'" @click="emit('organization', 'archived'); emit('folder', ''); emit('source', '')">
        <NavIcon name="archive" />
        <span>归档</span>
        <small>{{ props.entries.filter(entry => stateFor(entry)?.archived).length }}</small>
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
        :style="{ paddingInlineStart: `${10 + folder.depth * 14}px` }"
        @click="emit('organization', 'active'); emit('folder', folder.id); emit('source', '')"
      >
        <NavIcon :name="folder.system_key === 'inbox' ? 'inbox' : 'folder'" />
        <span>{{ folder.name }}</span>
        <small>{{ folder.total_count }}</small>
      </button>
      <p v-if="!folderRows.length" class="collection-empty">没有匹配的资料文件夹</p>
      <button
        v-if="activeFolderRecord && !activeFolderRecord.system_key"
        type="button"
        class="collection-folder-manage"
        :aria-expanded="folderSettingsOpen"
        @click="folderSettingsOpen = !folderSettingsOpen"
      >
        <NavIcon name="settings" />
        <span>管理当前文件夹</span>
      </button>
      <div v-if="folderSettingsOpen && activeFolderRecord && !activeFolderRecord.system_key" class="collection-folder-settings">
        <label>
          <span>名称</span>
          <input v-model="folderName" type="text" maxlength="100" />
        </label>
        <button type="button" class="command-button" :disabled="busy || !folderName.trim()" @click="renameActiveFolder">重命名</button>
        <label>
          <span>父文件夹</span>
          <select v-model="folderParentId" :disabled="busy">
            <option value="">根级</option>
            <option
              v-for="folder in folders"
              :key="folder.id"
              :value="folder.id"
              :disabled="folder.id === activeFolderRecord.id"
            >{{ '　'.repeat(folder.depth) }}{{ folder.name }}</option>
          </select>
        </label>
        <button type="button" class="command-button" :disabled="busy" @click="moveActiveFolder">移动</button>
        <button type="button" class="command-button collection-folder-delete" :disabled="busy" @click="deleteActiveFolder">删除空文件夹…</button>
      </div>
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
      <button type="button" @click="emit('entities')"><NavIcon name="graph" />人物与关系</button>
      <button type="button" @click="emit('ask')"><NavIcon name="search" />在资料中提问</button>
      <button type="button" @click="emit('trash')"><NavIcon name="trash" />回收站 <small>{{ trashCount }}</small></button>
    </footer>
  </aside>
</template>
