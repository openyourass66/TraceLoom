<script setup lang="ts">
import { computed, onMounted, ref } from 'vue'
import { changeOrganization, type EntrySummary, type Organization, type OrganizationAction } from './workspace'
import { useWorkspacePage } from './workspacePage'

const props = defineProps<{ entries: EntrySummary[]; organization: Organization; initialId: string | null }>()
const emit = defineEmits<{ close: []; changed: [Organization]; busy: [boolean] }>()
const showPage = useWorkspacePage('organize')
const dialog = ref<HTMLDialogElement | null>(null)
const initial = props.entries.find((item) => item.id === props.initialId && item.kind !== 'memory')
const selected = ref(initial ? [initial.id] : [])
const query = ref('')
const limit = ref(60)
const action = ref<Exclude<OrganizationAction, 'create_category'>>('add_category')
const category = ref('')
const newName = ref('')
const busy = ref(false)
const error = ref('')
const message = ref('')

const actions = [
  { id: 'add_category', label: '添加分类' }, { id: 'remove_category', label: '移除分类' },
  { id: 'favorite', label: '收藏' }, { id: 'unfavorite', label: '取消收藏' },
  { id: 'archive', label: '归档' }, { id: 'unarchive', label: '取消归档' },
] as const
const requiresCategory = computed(() => action.value === 'add_category' || action.value === 'remove_category')
const matching = computed(() => {
  const term = query.value.trim().normalize('NFKC').toLocaleLowerCase()
  return props.entries.filter((item) => item.kind !== 'memory' && item.title.normalize('NFKC').toLocaleLowerCase().includes(term))
})

async function apply(change: OrganizationAction, ids: string[], name?: string): Promise<boolean> {
  if (busy.value) return false
  busy.value = true
  error.value = ''
  message.value = ''
  emit('busy', true)
  try {
    const next = await changeOrganization(change, ids, name)
    emit('changed', next)
    return true
  } catch {
    error.value = '整理失败，请刷新资料库后重试。'
    return false
  } finally {
    emit('busy', false)
    busy.value = false
  }
}

async function createCategory(): Promise<void> {
  const name = newName.value.trim()
  if (name && await apply('create_category', [], name)) {
    newName.value = ''
    category.value = name
    message.value = `分类「${name}」可用。`
  }
}

async function applyToSelection(): Promise<void> {
  if (await apply(action.value, selected.value, requiresCategory.value ? category.value : undefined)) {
    message.value = `已更新 ${selected.value.length} 条记录。`
  }
}

onMounted(() => showPage(dialog.value))
</script>

<template>
  <Teleport to="body">
    <dialog
      ref="dialog"
      class="confirmation-dialog organization-dialog"
      aria-labelledby="organization-title"
      @close="emit('close')"
      @cancel="busy && $event.preventDefault()"
    >
      <header class="dialog__header organization-header">
        <div class="organization-heading">
          <h2 id="organization-title">整理与批量管理</h2>
          <p class="organization-subtitle">搜索并勾选资料，统一调整分类、收藏或归档状态。</p>
        </div>
        <button type="button" class="button" :disabled="busy" @click="dialog?.close()">关闭</button>
      </header>

      <div class="organization-workspace">
        <section class="organization-library" aria-labelledby="organization-library-title" :aria-busy="busy">
          <div class="organization-library-heading">
            <h3 id="organization-library-title">资料目录</h3>
            <p class="organization-stats">
              <span><strong>{{ matching.length }}</strong> 条匹配</span>
              <span><strong>{{ selected.length }}</strong> / 100 条已选</span>
            </p>
          </div>

          <label class="organization-search" for="organization-query">
            <span>筛选条目标题</span>
            <input
              id="organization-query"
              v-model="query"
              type="search"
              placeholder="输入标题关键词"
              autocomplete="off"
              @input="limit = 60"
            />
          </label>

          <div class="organization-list-shell">
            <div v-if="!matching.length" class="organization-empty" role="status">
              <p>没有可整理的条目。</p>
              <p v-if="query.trim()">试试清除筛选关键词或查看其他资料。</p>
            </div>
            <ul v-else class="organization-entries" aria-label="可整理的资料条目">
              <li v-for="entry in matching.slice(0, limit)" :key="entry.id">
                <label class="organization-entry">
                  <input
                    v-model="selected"
                    type="checkbox"
                    :value="entry.id"
                    :disabled="busy || (selected.length >= 100 && !selected.includes(entry.id))"
                  />
                  <span class="organization-entry__body">
                    <span class="organization-entry__title">{{ entry.title }}</span>
                    <span class="organization-entry__meta">
                      <small v-if="organization.entries[entry.id]?.categories.length">{{ organization.entries[entry.id].categories.join('、') }}</small>
                      <small v-if="organization.entries[entry.id]?.favorite">收藏</small>
                      <small v-if="organization.entries[entry.id]?.archived">已归档</small>
                    </span>
                  </span>
                </label>
              </li>
            </ul>
          </div>

          <button v-if="matching.length > limit" type="button" class="button organization-more" :disabled="busy" @click="limit += 60">显示更多</button>
        </section>

        <aside class="organization-panel" aria-label="批量操作" :aria-busy="busy">
          <section class="organization-panel-section">
            <h3>新建分类</h3>
            <form class="organization-create" @submit.prevent="createCategory">
              <label class="organization-field" for="new-library-category">
                <span>分类名称</span>
                <input id="new-library-category" v-model="newName" type="text" maxlength="100" placeholder="输入新分类名称" />
              </label>
              <button type="submit" class="button" :disabled="busy || !newName.trim()">创建分类</button>
            </form>
          </section>

          <form class="organization-panel-section organization-batch" @submit.prevent="applyToSelection">
            <h3>批量操作</h3>
            <div class="organization-selection">
              <span>{{ selected.length }} / 100 条已选</span>
              <button v-if="selected.length" type="button" class="command-button" :disabled="busy" @click="selected = []">清除选择</button>
            </div>
            <label class="organization-field">
              <span>动作</span>
              <select v-model="action" aria-label="批量操作" :disabled="busy">
                <option v-for="option in actions" :key="option.id" :value="option.id">{{ option.label }}</option>
              </select>
            </label>
            <label v-if="requiresCategory" class="organization-field">
              <span>目标分类</span>
              <select v-model="category" aria-label="目标分类" :disabled="busy">
                <option value="">选择分类</option>
                <option v-for="name in organization.categories" :key="name" :value="name">{{ name }}</option>
              </select>
            </label>
            <button type="submit" class="button button--primary organization-apply" :disabled="busy || !selected.length || (requiresCategory && !category)">应用</button>
          </form>

          <div v-if="error || message" class="organization-feedback" aria-live="polite">
            <p v-if="error" role="alert">{{ error }}</p>
            <p v-else-if="message" role="status">{{ message }}</p>
          </div>
        </aside>
      </div>
    </dialog>
  </Teleport>
</template>

<style scoped>
.confirmation-dialog.organization-dialog {
  width: min(43rem, calc(100% - 2rem));
}
.confirmation-dialog.organization-dialog.workspace-page {
  width: auto;
  max-width: none;
  max-height: none;
}
.organization-dialog[open] {
  display: flex;
  flex-direction: column;
}
.organization-header { align-items: flex-start; }
.organization-heading { flex: 1; min-width: 0; }
.organization-subtitle {
  margin: .2rem 0 0;
  color: var(--muted);
  font-size: 13px;
}
.organization-workspace {
  display: grid;
  flex: 1 1 auto;
  grid-template-columns: minmax(0, 1fr) minmax(280px, 340px);
  gap: clamp(16px, 2.5vw, 32px);
  min-height: 0;
  overflow: hidden;
}
.organization-library {
  display: flex;
  flex-direction: column;
  gap: .6rem;
  min-width: 0;
  min-height: 0;
}
.organization-library-heading {
  display: flex;
  flex-wrap: wrap;
  align-items: baseline;
  justify-content: space-between;
  gap: .4rem 1rem;
}
.organization-library-heading h3,
.organization-panel h3 {
  margin: 0;
  font: 600 16px/1.4 var(--serif);
}
.organization-stats {
  display: flex;
  flex-wrap: wrap;
  gap: .3rem .8rem;
  margin: 0;
  color: var(--muted);
  font-size: 12px;
}
.organization-stats strong {
  color: var(--text);
  font-variant-numeric: tabular-nums;
}
.organization-search,
.organization-field {
  display: grid;
  gap: .3rem;
  min-width: 0;
}
.organization-search > span,
.organization-field > span {
  color: var(--muted);
  font-size: 12px;
}
.organization-search input,
.organization-field input,
.organization-field select {
  width: 100%;
  min-width: 0;
  min-height: 34px;
  padding: 4px 8px;
  border: 1px solid var(--border);
  border-radius: 7px;
  background: var(--surface);
}
.organization-list-shell {
  flex: 1;
  min-height: 0;
  overflow: auto;
  border: 1px solid var(--line);
  border-radius: 12px;
  background: var(--surface);
  scrollbar-gutter: stable;
}
.organization-entries {
  list-style: none;
  margin: 0;
  padding: 0;
}
.organization-entries li + li { border-top: 1px solid var(--line); }
.organization-entry {
  display: flex;
  align-items: flex-start;
  gap: .65rem;
  min-width: 0;
  padding: .7rem .85rem;
  cursor: pointer;
}
.organization-entry:hover { background: var(--hover); }
.organization-entry input {
  flex: none;
  margin-top: .2rem;
  accent-color: var(--accent);
}
.organization-entry__body {
  display: grid;
  flex: 1;
  gap: .25rem;
  min-width: 0;
}
.organization-entry__title {
  font-size: 13px;
  font-weight: 550;
  overflow-wrap: anywhere;
}
.organization-entry__meta {
  display: flex;
  flex-wrap: wrap;
  gap: .2rem .65rem;
  color: var(--muted);
}
.organization-entry__meta small {
  color: inherit;
  font-size: 12px;
  overflow-wrap: anywhere;
}
.organization-empty {
  margin: 0;
  padding: 2.5rem 1.5rem;
  color: var(--muted);
  text-align: center;
}
.organization-empty p { margin: 0; }
.organization-empty p + p {
  margin-top: .35rem;
  font-size: 12px;
}
.organization-more { align-self: center; }
.organization-panel {
  display: flex;
  flex-direction: column;
  gap: 1rem;
  min-width: 0;
  min-height: 0;
  padding: 1rem;
  overflow: auto;
  border: 1px solid var(--line);
  border-radius: 16px;
  background: var(--sidebar);
  scrollbar-gutter: stable;
}
.organization-panel-section {
  display: grid;
  gap: .6rem;
  margin: 0;
}
.organization-panel-section + .organization-panel-section {
  padding-top: 1rem;
  border-top: 1px solid var(--line);
}
.organization-create { display: grid; gap: .6rem; }
.organization-create .button,
.organization-apply { width: 100%; }
.organization-selection {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  justify-content: space-between;
  gap: .4rem;
  color: var(--muted);
  font-size: 12px;
}
.organization-selection .command-button {
  padding: 2px 5px;
  font-size: 12px;
}
.organization-feedback p {
  margin: 0;
  font-size: 13px;
  overflow-wrap: anywhere;
}
.organization-feedback [role="alert"] { color: var(--error); }
.organization-feedback [role="status"] { color: var(--muted); }
@media (max-width: 760px) {
  .organization-subtitle {
    font-size: 12px;
    text-wrap: pretty;
  }
  .organization-workspace {
    display: flex;
    flex: none;
    flex-direction: column;
    gap: 1rem;
    overflow: visible;
  }
  .organization-library,
  .organization-panel { flex: none; }
  .organization-library { min-height: auto; }
  .organization-list-shell {
    flex: none;
    overflow: visible;
  }
  .organization-panel { overflow: visible; }
}
</style>
