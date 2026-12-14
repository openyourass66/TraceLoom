<script setup lang="ts">
import { computed, onMounted, ref } from 'vue'
import {
  getEntry, isWorkspaceError, memoryEvolution, memoryNatureLabels, memoryTypeLabels, mergeMemory,
  privacyLabels, workspaceErrorText,
  type Entry, type EvolutionItem, type EvolutionPage, type MemorySource,
} from './workspace'

const props = defineProps<{ id: string; canMerge: boolean; targetVersion: number | null }>()
const emit = defineEmits<{ close: []; open: [id: string]; merged: [entry: Entry] }>()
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
const mergeTarget = ref('')
const mergeCurrent = ref<Entry>()
const mergeOther = ref<Entry>()
const mergeLoading = ref(false)
const mergeSubmitting = ref(false)
const mergeError = ref('')
const trashOther = ref(false)
let mergeRequest = 0
const conflict = (item: EvolutionItem) => item.timing === 'same_day' &&
  (item.signal === 'opposite' || item.signal === 'quantity' ||
    item.semantic_hint === 'possible_conflict')
const flagged = computed(() => rows.value.filter(conflict))
const visible = computed(() => onlyConflicts.value ? flagged.value : rows.value)
const mergeBlockReason = computed(() => {
  if (!props.canMerge) return '编辑器中有未保存修改、版本冲突或正在保存，不能合并。'
  const current = mergeCurrent.value
  const other = mergeOther.value
  if (!current || !other) return ''
  if (current.id !== props.id) return '当前记忆已切换，请关闭后重试。'
  if (props.targetVersion === null || current.version !== props.targetVersion) {
    return '编辑器中的版本与已保存记忆不一致，请刷新两边内容后重试。'
  }
  if (current.deleted_at || other.deleted_at || !current.memory || !other.memory) {
    return '其中一条记忆已不可用，请刷新。'
  }
  if (current.memory.locked || other.memory.locked) return '已锁定的记忆不能合并。'
  if (hasChangedSource(current) || hasChangedSource(other)) {
    return '引用的原文已改版或不可用，不能合并。'
  }
  return ''
})
const canSubmitMerge = computed(() => Boolean(mergeTarget.value) &&
  Boolean(mergeCurrent.value) && Boolean(mergeOther.value) &&
  mergeBlockReason.value === '' && !mergeLoading.value && !mergeSubmitting.value)
const mergeButtonTitle = computed(() => props.canMerge ? '' : '请先保存当前修改或处理版本冲突后再合并。')

function entryDate(entry: Entry | undefined): string {
  if (!entry) return ''
  return entry.event_date || entry.created_at.slice(0, 10) + ' 记录'
}

function entryMeta(entry: Entry | undefined): string {
  if (!entry) return ''
  const type = entry.memory?.memory_type ? memoryTypeLabels[entry.memory.memory_type] : '未标注类型'
  const nature = entry.memory ? memoryNatureLabels[entry.memory.nature] : ''
  const privacy = privacyLabels[entry.privacy_level ?? (entry.private ? 'local_only' : 'normal')]
  return [type, nature, privacy].filter(Boolean).join(' · ')
}

function sourceList(entry: Entry | undefined): MemorySource[] {
  return entry?.memory?.sources ?? []
}

function sourceState(source: MemorySource): string {
  if (source.status === 'changed') return '已改版，引用保留原版本'
  if (source.status === 'unavailable') return '原文不可用'
  return '原文可用'
}

function hasChangedSource(entry: Entry): boolean {
  return (entry.memory?.sources ?? []).some((source) => source.status !== 'current')
}

async function prepareMerge(item: EvolutionItem): Promise<void> {
  if (!props.canMerge || mergeSubmitting.value) return
  const request = ++mergeRequest
  mergeTarget.value = item.id
  mergeCurrent.value = undefined
  mergeOther.value = undefined
  mergeLoading.value = true
  mergeError.value = ''
  trashOther.value = false
  try {
    const [current, other] = await Promise.all([getEntry(props.id), getEntry(item.id)])
    if (request !== mergeRequest) return
    if (current.deleted_at || other.deleted_at || !current.memory || !other.memory) {
      mergeError.value = '其中一条记忆已不可用，请刷新。'
      return
    }
    mergeCurrent.value = current
    mergeOther.value = other
  } catch {
    if (request === mergeRequest) mergeError.value = '无法读取两边完整内容，请刷新后重试。'
  } finally {
    if (request === mergeRequest) mergeLoading.value = false
  }
}

function cancelMerge(): void {
  mergeRequest += 1
  mergeTarget.value = ''
  mergeCurrent.value = undefined
  mergeOther.value = undefined
  mergeLoading.value = false
  mergeError.value = ''
  trashOther.value = false
}

async function confirmMerge(): Promise<void> {
  const current = mergeCurrent.value
  const other = mergeOther.value
  if (!current || !other || !canSubmitMerge.value) return
  mergeSubmitting.value = true
  mergeError.value = ''
  try {
    const merged = await mergeMemory(props.id, {
      expected_version: current.version,
      other_id: other.id,
      other_version: other.version,
      trash_other: trashOther.value,
    })
    mergeTarget.value = ''
    emit('merged', merged)
  } catch (error) {
    if (isWorkspaceError(error, 'VERSION_CONFLICT')) {
      mergeCurrent.value = undefined
      mergeOther.value = undefined
      mergeError.value = '其中一条记忆已有更新，请刷新两边内容后重试。'
    } else {
      const text = workspaceErrorText(error)
      mergeError.value = text && /^[A-Z][A-Z_]+$/.test(text)
        ? `合并失败（${text}），请刷新后重试。`
        : '合并失败，请刷新后重试。'
    }
  } finally {
    mergeSubmitting.value = false
  }
}

function clue(item: EvolutionItem) {
  if (item.signal === 'anchor') return '当前记忆'
  if (item.semantic_hint === 'possible_duplicate') {
    return item.timing === 'unknown'
      ? '可能重复 · 日期待核对，语义近似'
      : '可能重复 · 语义近似，待核对'
  }
  if (item.semantic_hint === 'possible_conflict') {
    if (item.timing === 'same_day') return '可能冲突 · 语义近似但倾向相反，待核对'
    if (item.timing === 'unknown') return '日期待核对 · 语义近似但倾向相反'
    return '演变线索 · 语义近似但倾向相反'
  }
  if (item.signal === 'same') return '表述相同或等价'
  if (item.signal === 'different') return ''
  const reason = item.signal === 'quantity' ? '数值不同' : '倾向相反'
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
    if (!mergeSubmitting.value) cancelMerge()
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
        <small>按事件日期排列，缺失时用记录日期。同名或同标签的同类型短文本可获得本地语义提示。请核对出处后决定是否合并。跨日出现相反表述时保留为演变线索。</small>
        <p v-if="error" role="alert">{{ error }} <button class="button" @click="load()">重试</button></p>
        <p v-else-if="!busy && !visible.length">已加载的记录中没有匹配项。</p>
        <p v-else-if="!busy && rows.length === 1 && !onlyConflicts">
          目前只有这条记忆。{{ crossSource ? '跨来源对照只比较引用了不同原文的其他记忆。' : '给不同标题的记忆添加相同标签，即可按标签对照。' }}
        </p>
        <ol>
          <li v-for="item in visible" :key="item.id" :class="{ active: item.id === id }">
            <div class="meta">
              <strong>{{ item.event_date || item.created_at.slice(0, 10) + ' 记录' }}</strong>
              <span
                v-if="clue(item)"
                :class="{ warning: conflict(item) }"
                :title="item.semantic_hint ? '本地语义模型仅提供待核对提示，不会自动合并或覆盖。' : ''"
              >{{ clue(item) }}</span>
            </div>
            <h3>{{ item.title }}</h3>
            <small>
              {{ item.memory_type ? memoryTypeLabels[item.memory_type] : '未标注类型' }} ·
              {{ memoryNatureLabels[item.nature] }} · {{ privacyLabels[item.privacy_level] }}{{ item.locked ? ' · 已锁定' : '' }}
            </small>
            <p>{{ detail?.id === item.id ? detail.body : item.excerpt + (item.truncated ? '…' : '') }}</p>
            <div class="controls">
              <button class="button" @click="inspect(item.id)">{{ checking === item.id ? '收起出处' : '核对出处' }}</button>
              <button
                v-if="item.id !== id"
                class="button"
                :disabled="!canMerge || mergeSubmitting"
                :title="mergeButtonTitle"
                @click="prepareMerge(item)"
              >
                合并到当前
              </button>
              <button v-if="item.id !== id" class="button" @click="emit('open', item.id)">打开记忆</button>
            </div>
            <section v-if="mergeTarget === item.id" class="merge" aria-label="合并记忆确认">
              <p v-if="mergeLoading" role="status">正在读取两边完整内容…</p>
              <template v-else-if="mergeCurrent && mergeOther">
                <div class="merge-compare">
                  <article>
                    <strong>当前记忆 · 保留属性</strong>
                    <small>{{ entryDate(mergeCurrent) }} · {{ entryMeta(mergeCurrent) }}</small>
                    <h4>{{ mergeCurrent.title }}</h4>
                    <p>{{ mergeCurrent.body }}</p>
                    <div v-for="source in sourceList(mergeCurrent)" :key="[source.entry_id, source.version, source.start, source.end].join(':')" class="merge-source">
                      <strong>{{ source.title }} · 第 {{ source.version }} 版</strong>
                      <small>{{ sourceState(source) }}</small>
                      <p v-if="source.excerpt">{{ source.excerpt }}</p>
                    </div>
                  </article>
                  <article>
                    <strong>另一条记忆 · 默认保留</strong>
                    <small>{{ entryDate(mergeOther) }} · {{ entryMeta(mergeOther) }}</small>
                    <h4>{{ mergeOther.title }}</h4>
                    <p>{{ mergeOther.body }}</p>
                    <div v-for="source in sourceList(mergeOther)" :key="[source.entry_id, source.version, source.start, source.end].join(':')" class="merge-source">
                      <strong>{{ source.title }} · 第 {{ source.version }} 版</strong>
                      <small>{{ sourceState(source) }}</small>
                      <p v-if="source.excerpt">{{ source.excerpt }}</p>
                    </div>
                  </article>
                </div>
                <p>
                  保留当前记忆的标题、类型和日期，合并两边的出处，隐私按双方及原文中最严格的等级处理。相同正文只留一份，不同正文分段追加。
                </p>
                <label>
                  <input v-model="trashOther" type="checkbox" :disabled="mergeSubmitting" />
                  合并后将另一条记忆移入废纸篓
                </label>
                <p v-if="mergeError" role="alert">{{ mergeError }}</p>
                <p v-else-if="mergeBlockReason" role="alert">{{ mergeBlockReason }}</p>
                <div class="controls">
                  <button class="button button--primary" :disabled="!canSubmitMerge" @click="confirmMerge">
                    {{ mergeSubmitting ? '正在合并…' : '确认合并' }}
                  </button>
                  <button class="button" :disabled="mergeSubmitting" @click="cancelMerge">取消</button>
                  <button class="button" :disabled="mergeSubmitting" @click="prepareMerge(item)">刷新两边内容</button>
                </div>
              </template>
              <template v-else>
                <p role="alert">{{ mergeError || '无法读取两边完整内容，请刷新后重试。' }}</p>
                <div class="controls">
                  <button class="button" :disabled="mergeSubmitting" @click="prepareMerge(item)">刷新</button>
                  <button class="button" :disabled="mergeSubmitting" @click="cancelMerge">取消</button>
                </div>
              </template>
            </section>
            <template v-if="checking === item.id">
              <p v-if="detailError" role="alert">{{ detailError }}</p>
              <p v-else-if="!detail">正在读取…</p>
              <section v-for="source in detail?.memory?.sources" :key="[source.entry_id, source.version, source.start, source.end].join(':')" class="source">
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
.merge { margin: .65rem 0; padding: .75rem; border: 1px solid var(--line); border-radius: 6px; }
.merge-compare { display: grid; grid-template-columns: repeat(auto-fit, minmax(15rem, 1fr)); gap: .75rem; }
.merge-compare article { min-width: 0; padding: .65rem; background: var(--sidebar); border-radius: 6px; }
.merge-compare h4 { margin: .35rem 0; }
.merge-source { margin-top: .5rem; padding-top: .5rem; border-top: 1px solid var(--line); }
.merge-source small { display: block; }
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
