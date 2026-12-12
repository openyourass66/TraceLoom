<script setup lang="ts">
import { computed, onMounted, ref } from 'vue'
import {
  getEntry, memoryEvolution, memoryNatureLabels, memoryTypeLabels, privacyLabels,
  type Entry, type EvolutionItem, type EvolutionPage,
} from './workspace'

const props = defineProps<{ id: string }>()
const emit = defineEmits<{ close: []; open: [id: string] }>()
const dialog = ref<HTMLDialogElement>()
const page = ref<EvolutionPage>()
const rows = ref<EvolutionItem[]>([])
const tag = ref('')
const crossSource = ref(false)
const busy = ref(false)
const error = ref('')
const detail = ref<Entry>()
const checking = ref('')
const detailError = ref('')
const onlyConflicts = ref(false)
const conflict = (item: EvolutionItem) => item.timing === 'same_day' &&
  (item.signal === 'opposite' || item.signal === 'quantity')
const flagged = computed(() => rows.value.filter(conflict))
const visible = computed(() => onlyConflicts.value ? flagged.value : rows.value)

function clue(item: EvolutionItem) {
  if (item.signal === 'anchor') return '当前记忆'
  if (item.signal === 'same') return '表述相同'
  if (item.signal === 'different') return ''
  const reason = item.signal === 'quantity' ? '数值不同' : '肯定与否定'
  if (item.timing === 'unknown') return '日期待核对 · ' + reason
  return (conflict(item) ? '可能冲突 · ' : '变化线索 · ') + reason
}

async function load(offset = 0) {
  if (busy.value) return
  busy.value = true
  error.value = ''
  if (!offset) {
    rows.value = []
    onlyConflicts.value = false
    checking.value = ''
    detail.value = undefined
  }
  try {
    const result = await memoryEvolution(
      props.id, crossSource.value ? null : tag.value || null, offset, crossSource.value,
    )
    page.value = result
    rows.value.push(...result.results)
  } catch {
    error.value = '无法读取演变记录，请确认记忆仍可用。'
  } finally {
    busy.value = false
  }
}

function changeCrossSource() {
  if (crossSource.value) tag.value = ''
  void load()
}

async function inspect(id: string) {
  checking.value = checking.value === id ? '' : id
  detail.value = undefined
  detailError.value = ''
  if (!checking.value) return
  try {
    const entry = await getEntry(id)
    if (!entry.memory || entry.deleted_at) throw new Error()
    if (checking.value === id) detail.value = entry
  } catch {
    if (checking.value === id) detailError.value = '无法核对这条记忆，请刷新。'
  }
}

onMounted(() => {
  dialog.value?.showModal()
  void load()
})
</script>

<template>
  <Teleport to="body">
    <dialog ref="dialog" class="confirmation-dialog evolution" aria-labelledby="evolution-heading" @close="emit('close')">
      <header class="dialog__header">
        <h2 id="evolution-heading">记忆演变</h2>
        <button class="button" @click="dialog?.close()">关闭</button>
      </header>
      <div class="dialog__body">
        <section v-if="page" class="anchor">
          <small>对照基准 · 当前已保存版本 · {{ page.event_date || '未填事件日期' }}</small>
          <h3>{{ page.title }}</h3>
          <p>{{ page.excerpt }}</p>
        </section>
        <div v-if="page" class="controls">
          <label>对照范围
            <select v-model="tag" :disabled="busy || crossSource" @change="load()">
              <option value="">同名记忆</option>
              <option v-for="name in page.tags" :key="name" :value="name">标签 · {{ name }}</option>
            </select>
          </label>
          <label>
            <input v-model="crossSource" type="checkbox" :disabled="busy" @change="changeCrossSource" />
            跨来源对照
          </label>
          <label><input v-model="onlyConflicts" type="checkbox" /> 仅看可能冲突（已加载 {{ flagged.length }} 条）</label>
          <button class="button" :disabled="busy" @click="load()">刷新</button>
        </div>
        <small v-if="crossSource">跨来源对照不限标题和标签，只比较引用了不同原文、且原文仍可用的记忆。同来源的记忆不会重复对照。</small>
        <small v-else>按同名标题或标签对照。</small>
        <small>按事件日期从早到晚排列，缺失时用记录日期。提示仅比较短文本中明显的否定和数值差异，请结合出处判断。</small>
        <p v-if="error" role="alert">{{ error }} <button class="button" @click="load()">重试</button></p>
        <p v-else-if="!busy && !visible.length">已加载的记录中没有匹配项。</p>
        <p v-else-if="!busy && rows.length === 1 && !onlyConflicts">
          目前只有这条记忆。{{ crossSource ? '跨来源对照只比较引用了不同原文的其他记忆。' : '给不同标题的记忆添加相同标签，即可按标签对照。' }}
        </p>
        <ol>
          <li v-for="item in visible" :key="item.id" :class="{ active: item.id === id }">
            <div class="meta">
              <strong>{{ item.event_date || item.created_at.slice(0, 10) + ' 记录' }}</strong>
              <span v-if="clue(item)" :class="{ warning: conflict(item) }">{{ clue(item) }}</span>
            </div>
            <h3>{{ item.title }}</h3>
            <small>
              {{ item.memory_type ? memoryTypeLabels[item.memory_type] : '未分类' }} ·
              {{ memoryNatureLabels[item.nature] }} · {{ privacyLabels[item.privacy_level] }}{{ item.locked ? ' · 已锁定' : '' }}
            </small>
            <p>{{ detail?.id === item.id ? detail.body : item.excerpt + (item.truncated ? '…' : '') }}</p>
            <div class="controls">
              <button class="button" @click="inspect(item.id)">{{ checking === item.id ? '收起出处' : '核对出处' }}</button>
              <button v-if="item.id !== id" class="button" @click="emit('open', item.id)">打开记忆</button>
            </div>
            <template v-if="checking === item.id">
              <p v-if="detailError" role="alert">{{ detailError }}</p>
              <p v-else-if="!detail">正在读取…</p>
              <section v-for="source in detail?.memory?.sources" :key="source.entry_id" class="source">
                <strong>{{ source.title }} · 第 {{ source.version }} 版</strong>
                <p v-if="source.excerpt">{{ source.excerpt }}</p>
                <small v-if="source.status === 'changed'">来源已改版，引用保留原版本。</small>
                <small v-if="source.status === 'unavailable'">原文不可用</small>
                <button v-else class="button" @click="emit('open', source.entry_id)">打开原文</button>
              </section>
            </template>
          </li>
        </ol>
        <p v-if="busy" role="status">正在读取…</p>
        <button v-else-if="page && page.next_offset !== null && !error" class="button" @click="load(page.next_offset)">加载更多记忆</button>
      </div>
    </dialog>
  </Teleport>
</template>

<style scoped>
.evolution { width: min(46rem, calc(100% - 2rem)); }
.dialog__body { max-height: calc(88vh - 6rem); overflow: auto; overflow-wrap: anywhere; }
.anchor, .source { padding: .8rem; background: var(--sidebar); border-radius: 6px; }
.source { margin-top: .6rem; }
small { color: var(--muted); }
h3, p { margin: .35rem 0; }
p { white-space: pre-wrap; }
.controls, .meta { display: flex; align-items: center; gap: .6rem; flex-wrap: wrap; }
.controls { margin: .65rem 0; }
select { max-width: 14rem; padding: .3rem; }
ol { list-style: none; margin: 1rem 0 0 .45rem; padding: 0 0 0 1.1rem; border-left: 1px solid var(--line); }
li { position: relative; padding-bottom: .9rem; }
li::before { content: ''; position: absolute; left: -1.4rem; top: .35rem; width: .55rem; height: .55rem; border-radius: 50%; background: var(--muted); }
li.active::before { background: var(--accent); }
.meta { color: var(--accent); }
.warning, [role=alert] { color: var(--error); }
</style>
