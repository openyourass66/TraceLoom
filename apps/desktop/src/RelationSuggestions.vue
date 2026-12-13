<script setup lang="ts">
import { ref, watch } from 'vue'
import {
  decideRelation, itemKinds, relationshipError, suggestRelations,
  type RelationSuggestion,
} from './relationships'
import { privacyLabels } from './workspace'

const props = defineProps<{ id: string; reading: boolean }>()
const emit = defineEmits<{ accepted: [] }>()
const items = ref<RelationSuggestion[]>([])
const more = ref(false)
const busy = ref(false)
const loading = ref(false)
const error = ref('')
const notice = ref('')
const descriptions = ref<Record<string, string>>({})
let revision = 0

async function load() {
  const ticket = ++revision
  loading.value = true
  error.value = ''
  try {
    const page = await suggestRelations(props.id)
    if (ticket !== revision) return
    items.value = page.items
    more.value = page.more
  } catch (reason) {
    if (ticket === revision) error.value = relationshipError(reason)
  } finally {
    if (ticket === revision) loading.value = false
  }
}

watch(() => props.reading, reading => {
  if (reading) {
    revision += 1
    loading.value = true
  } else void load()
}, { immediate: true })

async function decide(item: RelationSuggestion, accept: boolean) {
  if (busy.value || loading.value) return
  busy.value = true
  notice.value = ''
  try {
    await decideRelation(props.id, item, accept, descriptions.value[item.key] ?? '')
    delete descriptions.value[item.key]
    items.value = items.value.filter(row => row.key !== item.key)
    notice.value = accept ? '已建立关系并保留原文出处。' : '已忽略本版本的这条建议。'
    if (accept) emit('accepted')
    else if (more.value) await load()
  } catch (reason) {
    error.value = relationshipError(reason)
  } finally {
    busy.value = false
  }
}
</script>

<template>
  <details class="suggestions">
    <summary>关系建议 · {{ loading ? '正在查找…' : error ? '请核对' : items.length + (more ? '+' : '') }}</summary>
    <header>
      <small>仅在本机分析已保存正文，确认后才写入。忽略只对当前版本生效。</small>
      <button type="button" class="button" :disabled="busy || loading" @click="load">刷新建议</button>
    </header>
    <p v-if="error" role="alert">{{ error }}</p>
    <p v-if="notice" role="status">{{ notice }}</p>
    <p v-if="!loading && !items.length && !error">未找到新关联。可在正文提及已有名称，或单独一行写「项目：青松」等标注。</p>
    <article v-for="item in items" :key="item.key">
      <strong>{{ item.label }}</strong>
      <small> · {{ itemKinds[item.item_kind] }} · {{ item.target_id ? item.target_id.slice(-8) : '将新建实体' }} · {{ privacyLabels[item.privacy_level] }}</small>
      <p>{{ item.reason }} · 原文第 {{ item.source.version }} 版</p>
      <blockquote>{{ item.excerpt }}</blockquote>
      <div>
        <select v-model="item.type" aria-label="建议关系类型" :disabled="busy">
          <option v-if="['person', 'project', 'topic'].includes(item.item_kind)" value="involves">涉及</option>
          <option v-if="['project', 'topic'].includes(item.item_kind)" value="belongs_to">属于</option>
          <option value="related">相关</option>
        </select>
        <input v-model="descriptions[item.key]" aria-label="关系说明" placeholder="关系说明（可选）" maxlength="2000" :disabled="busy" />
        <button type="button" class="button" :disabled="busy || loading" @click="decide(item, false)">忽略</button>
        <button type="button" class="button button--primary" :disabled="busy || loading" @click="decide(item, true)">确认关联</button>
      </div>
    </article>
    <small v-if="more">当前显示前 30 条，处理后将补充后续建议。</small>
  </details>
</template>

<style scoped>
.suggestions { margin: .75rem 0; border: 1px solid var(--line); border-radius: .5rem; padding: .7rem; }
summary { cursor: pointer; color: var(--accent); font-weight: 600; }
header, article div { display: flex; align-items: center; gap: .4rem; flex-wrap: wrap; margin-top: .5rem; }
article { padding: .75rem 0; margin-top: .5rem; border-top: 1px solid var(--line); overflow-wrap: anywhere; }
p, blockquote { margin: .35rem 0; }
blockquote { padding: .55rem; background: var(--sidebar); white-space: pre-wrap; }
input { flex: 1 1 8rem; min-width: 0; }
small, p { color: var(--muted); }
[role=alert] { color: var(--error); }
</style>
