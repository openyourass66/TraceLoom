<script setup lang="ts">
import { computed, ref } from 'vue'
import NavIcon from './NavIcon.vue'
import type { EntrySummary, KnowledgeSource, Organization, OrganizationView } from './workspace'

const props = defineProps<{
  entries: EntrySummary[]
  organization: Organization
  activeCategory: string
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
}>()

const categorySearch = ref('')

const stateFor = (entry: EntrySummary) => props.organization.entries[entry.id]
const activeEntries = computed(() => props.entries.filter(entry => !stateFor(entry)?.archived))
const count = (predicate: (entry: EntrySummary) => boolean) => activeEntries.value.filter(predicate).length

const categoryRows = computed(() => {
  const query = categorySearch.value.trim().toLocaleLowerCase('zh-CN')
  return props.organization.categories
    .filter(name => !query || name.toLocaleLowerCase('zh-CN').includes(query))
    .map(name => ({
      name,
      count: count(entry =>
        entry.category === name || Boolean(stateFor(entry)?.categories.includes(name)),
      ),
    }))
    .sort((left, right) => right.count - left.count || left.name.localeCompare(right.name, 'zh-CN'))
})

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
  <aside class="knowledge-collections" aria-label="知识库分类">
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
      <input v-model="categorySearch" type="search" aria-label="筛选分类" placeholder="筛选分类" />
    </label>

    <nav class="collection-block" aria-label="知识库分类">
      <button
        type="button"
        :aria-pressed="organizationView === 'active' && !activeCategory"
        @click="emit('organization', 'active'); emit('category', ''); emit('source', '')"
      >
        <NavIcon name="note" />
        <span>全部资料</span>
        <small>{{ activeEntries.length }}</small>
      </button>
      <button
        type="button"
        :aria-pressed="activeCategory === '收集箱'"
        @click="emit('organization', 'active'); emit('category', '收集箱'); emit('source', '')"
      >
        <NavIcon name="inbox" />
        <span>收集箱</span>
        <small>{{ count(entry => !entry.category) }}</small>
      </button>
      <button
        type="button"
        @click="emit('autoOrganize')"
      >
        <NavIcon name="auto" />
        <span>待整理</span>
        <small>{{ pendingOrganization ?? '—' }}</small>
      </button>
      <button type="button" :aria-pressed="organizationView === 'favorite'" @click="emit('organization', 'favorite'); emit('category', ''); emit('source', '')">
        <NavIcon name="star" />
        <span>收藏</span>
        <small>{{ activeEntries.filter(entry => stateFor(entry)?.favorite).length }}</small>
      </button>
      <button type="button" :aria-pressed="organizationView === 'archived'" @click="emit('organization', 'archived'); emit('category', ''); emit('source', '')">
        <NavIcon name="archive" />
        <span>归档</span>
        <small>{{ props.entries.filter(entry => stateFor(entry)?.archived).length }}</small>
      </button>
    </nav>

    <section class="collection-block">
      <header>
        <h2>分类</h2>
        <button type="button" aria-label="整理分类" :disabled="!ready || busy" @click="emit('organize')">
          <NavIcon name="settings" />
        </button>
      </header>
      <button
        v-for="category in categoryRows"
        :key="category.name"
        type="button"
        :aria-pressed="activeCategory === category.name"
        @click="emit('organization', 'active'); emit('category', category.name); emit('source', '')"
      >
        <NavIcon name="folder" />
        <span>{{ category.name }}</span>
        <small>{{ category.count }}</small>
      </button>
      <p v-if="!categoryRows.length" class="collection-empty">没有匹配的分类</p>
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
