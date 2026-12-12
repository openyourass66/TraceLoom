<script setup lang="ts">
import { computed, onMounted, ref } from 'vue'
import { changeOrganization, type EntrySummary, type Organization, type OrganizationAction } from './workspace'

const props = defineProps<{ entries: EntrySummary[]; organization: Organization; initialId: string | null }>()
const emit = defineEmits<{ close: []; changed: [Organization]; busy: [boolean] }>()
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

onMounted(() => dialog.value?.showModal())
</script>

<template>
  <Teleport to="body">
    <dialog ref="dialog" class="confirmation-dialog organization-dialog" aria-labelledby="organization-title" @close="emit('close')" @cancel="busy && $event.preventDefault()">
      <header class="dialog__header">
        <h2 id="organization-title">整理资料</h2>
        <button type="button" class="button" :disabled="busy" @click="dialog?.close()">关闭</button>
      </header>
      <div class="dialog__body organization-body">
        <form class="organization-create" @submit.prevent="createCategory">
          <label for="new-library-category">新分类</label>
          <input id="new-library-category" v-model="newName" type="text" maxlength="100" />
          <button type="submit" class="button" :disabled="busy || !newName.trim()">创建分类</button>
        </form>
        <label for="organization-query">筛选条目标题</label>
        <input id="organization-query" v-model="query" type="search" @input="limit = 60" />
        <p v-if="!matching.length">没有可整理的条目。</p>
        <ul v-else class="organization-entries">
          <li v-for="entry in matching.slice(0, limit)" :key="entry.id">
            <label>
              <input v-model="selected" type="checkbox" :value="entry.id" :disabled="busy || (selected.length >= 100 && !selected.includes(entry.id))" />
              <span>{{ entry.title }}</span>
              <small v-if="organization.entries[entry.id]?.categories.length">{{ organization.entries[entry.id].categories.join('、') }}</small>
              <small v-if="organization.entries[entry.id]?.favorite">收藏</small>
              <small v-if="organization.entries[entry.id]?.archived">已归档</small>
            </label>
          </li>
        </ul>
        <button v-if="matching.length > limit" type="button" class="button" @click="limit += 60">显示更多</button>
        <p v-if="error" role="alert">{{ error }}</p>
        <p v-else-if="message" role="status">{{ message }}</p>
      </div>
      <form class="confirmation-dialog__actions organization-actions" @submit.prevent="applyToSelection">
        <span>{{ selected.length }} / 100 条已选</span>
        <button v-if="selected.length" type="button" class="command-button" :disabled="busy" @click="selected = []">清除选择</button>
        <select v-model="action" aria-label="批量操作" :disabled="busy">
          <option v-for="option in actions" :key="option.id" :value="option.id">{{ option.label }}</option>
        </select>
        <select v-if="requiresCategory" v-model="category" aria-label="目标分类" :disabled="busy">
          <option value="">选择分类</option>
          <option v-for="name in organization.categories" :key="name" :value="name">{{ name }}</option>
        </select>
        <button type="submit" class="button button--primary" :disabled="busy || !selected.length || (requiresCategory && !category)">应用</button>
      </form>
    </dialog>
  </Teleport>
</template>

<style scoped>
.organization-dialog { width: min(43rem, calc(100% - 2rem)); }
.organization-body { max-height: 58vh; overflow: auto; }
.organization-create, .organization-actions { display: flex; align-items: center; gap: .35rem; flex-wrap: wrap; }
.organization-create { margin-bottom: .8rem; }
.organization-create input, .organization-body > input { min-width: 7rem; max-width: 100%; }
.organization-body > label { display: block; margin-bottom: .2rem; }
.organization-entries { list-style: none; padding: 0; margin: .5rem 0; }
.organization-entries li { border-bottom: 1px solid var(--line); }
.organization-entries label { display: flex; align-items: center; flex-wrap: wrap; gap: .4rem; padding-block: .4rem; overflow-wrap: anywhere; }
.organization-entries small { color: var(--muted); }
</style>
