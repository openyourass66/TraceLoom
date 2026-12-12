<script setup lang="ts">
import { computed, nextTick, onBeforeUnmount, onMounted, ref, watch } from 'vue'
import {
  entityKinds, itemKinds, listEntities, relationshipError, type Entity,
} from './relationships'
import {
  memoryTypeLabels, type MemoryType, timelineEntries, type EntryKind, type TimelineItem, type TimelineQuery,
} from './workspace'

const emit = defineEmits<{ close: []; openEntry: [id: string] }>()

const dialog = ref<HTMLDialogElement | null>(null)
const dateToInput = ref<HTMLInputElement | null>(null)

const entityId = ref('')
const memoryType = ref<MemoryType | ''>('')
const kind = ref<EntryKind | 'all'>('all')
const dateFrom = ref('')
const dateTo = ref('')

const entities = ref<Entity[]>([])
const entityLoading = ref(false)
const entityError = ref('')
const items = ref<TimelineItem[]>([])
const nextOffset = ref<number | null>(null)
const applied = ref<Omit<TimelineQuery, 'offset'> | null>(null)
const busy = ref(false)
const pageError = ref('')
const rangeError = ref('')

const entryKinds: EntryKind[] = ['note', 'journal', 'memory']
const hasAppliedFilters = computed(() => Boolean(
  applied.value &&
  (applied.value.memory_type || applied.value.kind || applied.value.entity_id || applied.value.date_from || applied.value.date_to),
))
const entityUnavailable = computed(() => !entityLoading.value && !entities.value.length && Boolean(entityError.value))

let entityRequest = 0
let pageRequest = 0

function entityLabel(item: Entity): string {
  return `${item.name} · ${entityKinds[item.kind]} · ${item.id.slice(-8)}`
}

function dateSourceLabel(item: TimelineItem): string {
  return item.date_source === 'event' ? '事件日期' : '创建日期（UTC）'
}

function currentQuery(): Omit<TimelineQuery, 'offset'> {
  return {
    kind: kind.value === 'all' ? null : kind.value,
    memory_type: kind.value === 'memory' ? memoryType.value || null : null,
    entity_id: entityId.value || null,
    date_from: dateFrom.value || null,
    date_to: dateTo.value || null,
  }
}

async function loadEntities(): Promise<void> {
  const ticket = ++entityRequest
  entityError.value = ''
  entityLoading.value = true
  try {
    const result = await listEntities()
    if (ticket !== entityRequest) return
    entities.value = result
    if (entityId.value && !result.some((item) => item.id === entityId.value)) {
      entityId.value = ''
    }
  } catch (reason) {
    if (ticket === entityRequest) {
      entityError.value = `无法读取实体列表：${relationshipError(reason)}`
    }
  } finally {
    if (ticket === entityRequest) entityLoading.value = false
  }
}

async function loadFirstPage(query: Omit<TimelineQuery, 'offset'>): Promise<void> {
  const ticket = ++pageRequest
  applied.value = query
  items.value = []
  nextOffset.value = null
  pageError.value = ''
  busy.value = true
  try {
    const page = await timelineEntries({ ...query, offset: 0 })
    if (ticket !== pageRequest) return
    items.value = page.results
    nextOffset.value = page.next_offset
  } catch {
    if (ticket !== pageRequest) return
    pageError.value = '无法读取时间线，请重试。'
  } finally {
    if (ticket === pageRequest) busy.value = false
  }
}

async function loadMore(): Promise<void> {
  const query = applied.value
  const offset = nextOffset.value
  if (!query || offset === null || busy.value) return

  const ticket = ++pageRequest
  pageError.value = ''
  busy.value = true
  try {
    const page = await timelineEntries({ ...query, offset })
    if (ticket !== pageRequest) return
    items.value = [...items.value, ...page.results]
    nextOffset.value = page.next_offset
  } catch {
    if (ticket === pageRequest) pageError.value = '加载更多条目失败，请重试。'
  } finally {
    if (ticket === pageRequest) busy.value = false
  }
}

function applyFilters(): void {
  if (dateFrom.value && dateTo.value && dateFrom.value > dateTo.value) {
    rangeError.value = '开始日期不能晚于结束日期。'
    void nextTick(() => dateToInput.value?.focus())
    return
  }
  rangeError.value = ''
  void loadFirstPage(currentQuery())
}

function resetFilters(): void {
  entityId.value = ''
  kind.value = 'all'
  memoryType.value = ''
  dateFrom.value = ''
  dateTo.value = ''
  rangeError.value = ''
  void loadFirstPage(currentQuery())
}

function retryResults(): void {
  if (items.value.length && nextOffset.value !== null) {
    void loadMore()
  } else if (applied.value) {
    void loadFirstPage(applied.value)
  } else {
    applyFilters()
  }
}

function openEntry(id: string): void {
  dialog.value?.close()
  emit('openEntry', id)
}

watch([dateFrom, dateTo], () => {
  if (rangeError.value) rangeError.value = ''
})

onMounted(() => {
  dialog.value?.showModal()
  void loadEntities()
  void loadFirstPage(currentQuery())
})
onBeforeUnmount(() => {
  entityRequest += 1
  pageRequest += 1
})
</script>

<template>
  <Teleport to="body">
    <dialog
      ref="dialog"
      class="confirmation-dialog timeline-dialog"
      aria-labelledby="timeline-dialog-title"
      @close="emit('close')"
    >
      <header class="dialog__header">
        <h2 id="timeline-dialog-title">时间线</h2>
        <button type="button" class="button" @click="dialog?.close()">关闭</button>
      </header>

      <div class="timeline-layout">
        <form class="timeline-filters" aria-label="时间线筛选" @submit.prevent="applyFilters">
          <div class="timeline-fields">
            <label class="timeline-field">
              <span>实体</span>
              <select
                v-model="entityId"
                :disabled="entityLoading || entityUnavailable"
                :aria-busy="entityLoading"
              >
                <option value="">全部实体</option>
                <option v-for="item in entities" :key="item.id" :value="item.id">
                  {{ entityLabel(item) }}
                </option>
              </select>
            </label>
            <label class="timeline-field">
              <span>条目类型</span>
              <select v-model="kind">
                <option value="all">全部类型</option>
                <option v-for="value in entryKinds" :key="value" :value="value">
                  {{ itemKinds[value] }}
                </option>
              </select>
            </label>
            <label v-if="kind === 'memory'" class="timeline-field">
              <span>记忆类型</span>
              <select v-model="memoryType">
                <option value="">全部记忆类型</option>
                <option v-for="(label, value) in memoryTypeLabels" :key="value" :value="value">{{ label }}</option>
              </select>
            </label>
            <label class="timeline-field">
              <span>开始日期</span>
              <input
                v-model="dateFrom"
                type="date"
                :aria-invalid="rangeError ? 'true' : undefined"
                :aria-describedby="rangeError ? 'timeline-range-error' : undefined"
              />
            </label>
            <label class="timeline-field">
              <span>结束日期</span>
              <input
                ref="dateToInput"
                v-model="dateTo"
                type="date"
                :aria-invalid="rangeError ? 'true' : undefined"
                :aria-describedby="rangeError ? 'timeline-range-error' : undefined"
              />
            </label>
          </div>

          <p v-if="entityLoading" class="timeline-status" role="status">正在读取实体…</p>
          <div v-else-if="entityError" class="timeline-entity-error">
            <p class="timeline-error" role="alert">{{ entityError }}</p>
            <button type="button" class="button" @click="loadEntities">重试读取实体</button>
          </div>
          <p v-if="rangeError" id="timeline-range-error" class="timeline-error" role="alert">
            {{ rangeError }}
          </p>

          <div class="timeline-actions">
            <button type="submit" class="button button--primary" :disabled="busy">应用</button>
            <button type="button" class="button" :disabled="busy" @click="resetFilters">清空</button>
          </div>
        </form>

        <div class="timeline-results" :aria-busy="busy">
          <p v-if="busy && !items.length" class="timeline-status" role="status">正在读取时间线…</p>
          <div v-else-if="pageError && !items.length" class="timeline-message" role="alert">
            <p>{{ pageError }}</p>
            <button type="button" class="button" @click="retryResults">重试</button>
          </div>
          <p v-else-if="!items.length" class="timeline-message" role="status">
            {{ hasAppliedFilters ? '没有符合筛选条件的时间线条目。' : '时间线暂无条目。' }}
          </p>

          <ol v-if="items.length" class="timeline-list">
            <li v-for="item in items" :key="item.id">
              <button
                type="button"
                class="timeline-row"
                :title="item.title || '未命名条目'"
                @click="openEntry(item.id)"
              >
                <time class="timeline-date" :datetime="item.timeline_date">{{ item.timeline_date }}</time>
                <span class="timeline-text">
                  <span class="timeline-title">{{ item.title || '未命名条目' }}</span>
                  <span class="timeline-meta">
                    <span>{{ dateSourceLabel(item) }}</span>
                    <span>{{ item.memory_type ? memoryTypeLabels[item.memory_type] + '记忆' : itemKinds[item.kind] }}</span>
                    <span v-if="item.private">私密</span>
                  </span>
                </span>
              </button>
            </li>
          </ol>

          <div v-if="items.length && pageError" class="timeline-message" role="alert">
            <p>{{ pageError }}</p>
            <button type="button" class="button" @click="retryResults">重试</button>
          </div>
          <button
            v-if="items.length && nextOffset !== null && !pageError"
            type="button"
            class="button timeline-more"
            :disabled="busy"
            @click="loadMore"
          >
            {{ busy ? '正在加载…' : '加载更多' }}
          </button>
        </div>
      </div>
    </dialog>
  </Teleport>
</template>

<style>
.confirmation-dialog.timeline-dialog {
  width: min(760px, calc(100vw - 2rem));
  max-height: calc(100dvh - 2rem);
}
.timeline-dialog[open] {
  display: flex;
  flex-direction: column;
}
.timeline-dialog .dialog__header { flex-shrink: 0; }
.timeline-layout {
  display: flex;
  flex: 1;
  flex-direction: column;
  min-height: 0;
}
.timeline-filters {
  flex: none;
  padding: .8rem 1rem .7rem;
  border-bottom: 1px solid var(--line);
}
.timeline-fields {
  display: flex;
  flex-wrap: wrap;
  align-items: end;
  gap: .55rem .75rem;
}
.timeline-field {
  display: grid;
  flex: 1 1 10rem;
  gap: .25rem;
  min-width: 0;
}
.timeline-field span { color: var(--muted); font-size: 12px; }
.timeline-field :is(select, input) {
  width: 100%;
  min-width: 0;
  min-height: 32px;
  padding: 3px 7px;
  border: 1px solid #cbd3df;
  border-radius: 4px;
  background: var(--surface);
}
.timeline-field input[aria-invalid="true"] { border-color: var(--error); }
.timeline-actions {
  display: flex;
  flex-wrap: wrap;
  gap: .5rem;
  margin-top: .7rem;
}
.timeline-entity-error {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: .4rem .7rem;
  margin-top: .55rem;
}
.timeline-status { margin: .45rem 0 0; color: var(--muted); font-size: 13px; }
.timeline-error { margin: .45rem 0 0; color: var(--error); font-size: 13px; }
.timeline-entity-error .timeline-error { margin: 0; }
.timeline-results {
  flex: 1;
  min-height: 0;
  overflow: auto;
  padding: .35rem 1rem .9rem;
  scrollbar-gutter: stable;
}
.timeline-list { margin: 0; padding: 0; list-style: none; }
.timeline-row {
  display: grid;
  grid-template-columns: 6.6rem minmax(0, 1fr);
  gap: .75rem;
  width: 100%;
  padding: .62rem .3rem;
  border: 0;
  border-bottom: 1px solid var(--line);
  background: transparent;
  color: inherit;
  text-align: start;
  border-radius: 3px;
}
.timeline-row:hover { background: var(--hover); }
.timeline-row:focus-visible { outline-offset: -3px; }
.timeline-date {
  color: var(--muted);
  font-size: 13px;
  font-variant-numeric: tabular-nums;
}
.timeline-text { display: grid; gap: .25rem; min-width: 0; }
.timeline-title {
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
  font-size: 13px;
  font-weight: 550;
}
.timeline-meta {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: .35rem .8rem;
  color: var(--muted);
  font-size: 12px;
}
.timeline-message {
  margin: .75rem 0;
  padding: .7rem .8rem;
  border: 1px solid var(--line);
  border-radius: 4px;
  background: var(--sidebar);
}
.timeline-message p { margin: 0 0 .55rem; overflow-wrap: anywhere; }
.timeline-message p:last-child { margin-bottom: 0; }
.timeline-more { margin: .7rem auto 0; color: var(--accent); }
@media (max-width: 600px) {
  .timeline-layout { display: block; overflow: auto; }
  .timeline-fields { display: grid; grid-template-columns: repeat(2, minmax(0, 1fr)); }
  .timeline-results { overflow: visible; }
  .timeline-row { grid-template-columns: minmax(0, 1fr); gap: .2rem; }
}
</style>
