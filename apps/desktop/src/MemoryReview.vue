<script setup lang="ts">
import { computed, onMounted, ref, watch } from 'vue'
import {
  compareReview, type ReviewMatch, createMemory, dismissReview, getEntry, isWorkspaceError, memoryNatureLabels, memoryTypeLabels,
  pendingReviews, privacyLabels, updateMemory, type Entry, type EntrySummary, type MemoryNature,
  type MemorySource, type MemoryType, type MemoryWriteData, type PendingReview,
} from './workspace'

const props = defineProps<{ entries: EntrySummary[] }>()
const emit = defineEmits<{ close: []; saved: [] }>()
const dialog = ref<HTMLDialogElement>()
const items = ref<PendingReview[]>([])
const selected = ref('')
const current = computed(() => items.value.find(item => item.id === selected.value))
const target = ref<Entry | null>(null)
const targetId = ref('')
const title = ref('')
const body = ref('')
const topic = ref<MemoryType | ''>('')
const nature = ref<MemoryNature>('inference')
const date = ref('')
const busy = ref(false)
const error = ref('')
const notice = ref('')
const dismissing = ref(false)
const targets = computed(() => props.entries.filter(item => item.kind === 'memory'))
const matches = ref<ReviewMatch[]>([])
const compareFailed = ref(false)
const duplicate = computed(() => target.value &&
  target.value.body.normalize('NFKC').trim() === body.value.normalize('NFKC').trim())
watch(current, async (row, _, onCleanup) => {
  matches.value = []
  compareFailed.value = false
  if (!row?.source) return
  let active = true
  onCleanup(() => { active = false })
  try {
    const result = await compareReview(row.id)
    if (active) matches.value = result
  } catch {
    if (active) compareFailed.value = true
  }
})
const canSave = computed(() => !busy.value && current.value?.source && topic.value &&
  title.value.trim() && body.value.trim() && (!targetId.value || target.value))

function reset(id: string) {
  selected.value = id
  dismissing.value = false
  target.value = null
  targetId.value = ''
  const row = current.value
  title.value = row?.source ? row.title : ''
  body.value = row?.source ? row.body : ''
  topic.value = ''
  nature.value = 'inference'
  date.value = ''
  error.value = ''
}

async function load() {
  busy.value = true
  try {
    items.value = await pendingReviews()
    reset(items.value[0]?.id ?? '')
  } catch {
    error.value = '读取待审核记忆失败，请关闭后重试。'
  } finally {
    busy.value = false
  }
}

function reference({ entry_id, version, start, end }: MemorySource) {
  return { entry_id, version, start, end }
}

async function chooseTarget() {
  target.value = null
  error.value = ''
  notice.value = ''
  if (!targetId.value) return
  busy.value = true
  try {
    const entry = await getEntry(targetId.value)
    const source = current.value?.source
    if (!entry.memory || entry.deleted_at || !source) throw new Error()
    if (entry.memory.locked) {
      error.value = '这条记忆已锁定，请选择其他记忆。'
      return
    }
    const prior = entry.memory.sources.find(item => item.entry_id === source.entry_id)
    if (prior && (prior.version !== source.version || prior.start !== source.start || prior.end !== source.end)) {
      error.value = '目标记忆已引用同一原文的其他片段或版本。可另存为新记忆，保留两份出处。'
      return
    }
    target.value = entry
    if (!topic.value) topic.value = entry.memory.memory_type ?? ''
  } catch {
    error.value = '目标记忆已不可用，请重新选择。'
  } finally {
    busy.value = false
  }
}

function finish(id: string, message: string) {
  items.value = items.value.filter(item => item.id !== id)
  reset(items.value[0]?.id ?? '')
  notice.value = message
}

async function dismiss() {
  if (busy.value || !current.value) return
  const id = selected.value
  busy.value = true
  try {
    await dismissReview(id)
    finish(id, '已移除候选，原文仍保留。')
  } catch {
    error.value = '移除失败，请重试。'
  } finally {
    busy.value = false
  }
}

async function approve() {
  const row = current.value
  if (!canSave.value || !row?.source || !topic.value) return
  const existing = target.value
  const sources = existing?.memory?.sources.map(reference) ?? []
  if (!sources.some(item => item.entry_id === row.source.entry_id)) sources.push(reference(row.source))
  const data: MemoryWriteData = {
    kind: 'memory', review_id: row.id, memory_type: topic.value, nature: nature.value,
    title: existing?.title ?? title.value.trim(), event_date: existing?.event_date ?? (date.value || null),
    body: existing && duplicate.value ? existing.body
      : existing ? [existing.body, body.value.trim()].filter(Boolean).join('\n\n') : body.value.trim(),
    tags: existing?.tags ?? [], category: existing?.category ?? null, private: existing?.private ?? false, sources,
  }
  busy.value = true
  try {
    if (existing) await updateMemory(existing.id, { ...data, expected_version: existing.version })
    else await createMemory(data)
    finish(row.id, existing ? '已合并为新版本，旧版可在历史中查看。' : '已确认并保存记忆。')
    emit('saved')
  } catch (cause) {
    error.value = isWorkspaceError(cause, 'VERSION_CONFLICT')
      ? '目标记忆已修改，请重新选择并核对。'
      : '未能保存。请检查来源是否已改版、候选是否仍有效或目标是否已锁定。'
  } finally {
    busy.value = false
  }
}

onMounted(() => {
  dialog.value?.showModal()
  void load()
})
</script>

<template>
  <Teleport to="body">
    <dialog ref="dialog" class="confirmation-dialog reviews" aria-labelledby="review-title"
      @close="emit('close')" @cancel="busy && $event.preventDefault()">
      <header class="dialog__header">
        <h2 id="review-title">待审核记忆 · {{ items.length }}</h2>
        <button class="button" :disabled="busy" @click="dialog?.close()">关闭</button>
      </header>
      <div class="dialog__body">
        <p v-if="notice" role="status">{{ notice }}</p>
        <p v-if="error" role="alert">{{ error }}</p>
        <p v-if="!items.length && !error">{{ busy ? '正在读取…' : '暂无待审核记忆。可从笔记或日记的「记忆候选」加入选段。' }}</p>
        <fieldset v-if="current" :disabled="busy">
          <label>候选
            <select :value="selected" @change="notice = ''; reset(($event.target as HTMLSelectElement).value)">
              <option v-for="(item, i) in items" :key="item.id" :value="item.id">
                {{ i + 1 }} · {{ item.source ? item.title : '来源不可用' }} · {{ new Date(item.created_at).toLocaleString() }}
              </option>
            </select>
          </label>
          <template v-if="current.source">
            <section>
              <strong>{{ current.source.title }} · 第 {{ current.source.version }} 版</strong>
              <span v-if="current.private"> · 私人</span>
              <p>{{ current.source.excerpt }}</p>
            </section>
            <small v-if="compareFailed">暂时无法对照已有记忆，请手工核对。</small>
            <details v-if="matches.length" open>
              <summary>与原候选相同或同名的记忆 · 最近 {{ matches.length }} 条</summary>
              <section v-for="match in matches" :key="match.id">
                <strong>{{ match.same_body ? '正文相同' : '同名，内容有差异' }} · {{ match.title }}</strong>
                <div>{{ match.event_date || match.created_at.slice(0, 10) + ' 记录' }} · {{ privacyLabels[match.privacy_level] }}</div>
                <p>{{ match.excerpt }}</p>
                <button class="button" :disabled="match.locked" @click="targetId = match.id; chooseTarget()">
                  {{ match.locked ? '已锁定' : '选择此记忆进行合并' }}
                </button>
              </section>
            </details>
            <label>保存方式
              <select v-model="targetId" @change="chooseTarget">
                <option value="">新建记忆</option>
                <option v-for="entry in targets" :key="entry.id" :value="entry.id">
                  合并到 {{ entry.title }} · {{ entry.event_date || entry.created_at.slice(0, 10) }} · {{ entry.id.slice(-6) }}
                </option>
              </select>
            </label>
            <section v-if="target?.memory">
              <strong>{{ target.title }} · {{ memoryNatureLabels[target.memory.nature] }} · {{ privacyLabels[target.privacy_level ?? 'normal'] }}</strong>
              <p>{{ target.body }}</p>
              <small>{{ duplicate ? '正文相同，只补充来源。' : '下方内容将追加到原正文。' }}原有日期、分类、标签和来源保留，类型及信息性质适用于合并后的整条记忆。</small>
            </section>
            <template v-if="!targetId">
              <label>标题<input v-model="title" maxlength="300" /></label>
              <label>事件日期<input v-model="date" type="date" /></label>
            </template>
            <label>{{ targetId ? '追加内容' : '记忆正文' }}<textarea v-model="body" rows="4"></textarea></label>
            <div class="choices">
              <label>记忆类型<select v-model="topic">
                <option value="" disabled>请选择</option>
                <option v-for="(label, key) in memoryTypeLabels" :key="key" :value="key">{{ label }}</option>
              </select></label>
              <label>信息性质<select v-model="nature">
                <option v-for="(label, key) in memoryNatureLabels" :key="key" :value="key">{{ label }}</option>
              </select></label>
            </div>
          </template>
          <p v-else>原文已更改、受限、不可用或涉及已遗忘片段。请移除此候选。</p>
        </fieldset>
      </div>
      <footer v-if="current" class="confirmation-dialog__actions">
        <button class="button" :disabled="busy" @click="dismissing ? dismiss() : dismissing = true">{{ dismissing ? '确认移除候选' : '移除…' }}</button>
        <button v-if="dismissing" class="button" :disabled="busy" @click="dismissing = false">取消</button>
        <button v-else-if="current.source" class="button button--primary" :disabled="!canSave" @click="approve">
          {{ targetId ? '确认合并' : '确认新建' }}
        </button>
      </footer>
    </dialog>
  </Teleport>
</template>

<style scoped>
.reviews { width: min(40rem, calc(100% - 2rem)); }
.dialog__body { max-height: calc(85vh - 10rem); overflow: auto; }
fieldset, label { display: grid; gap: .4rem; min-width: 0; }
fieldset { border: 0; padding: 0; margin: 0; gap: .8rem; }
input, textarea, select { min-width: 0; width: 100%; padding: .45rem; font: inherit; }
.choices { display: grid; grid-template-columns: repeat(2, minmax(0, 1fr)); gap: .7rem; }
section { background: var(--sidebar); padding: .75rem; overflow-wrap: anywhere; }
section p { white-space: pre-wrap; overflow: auto; max-height: 8rem; margin: .4rem 0; }
small { color: var(--muted); }
[role="alert"] { color: var(--error); }
</style>
