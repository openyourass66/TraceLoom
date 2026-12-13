<script setup lang="ts">
import NavIcon from './NavIcon.vue'
import { useWorkspacePage } from './workspacePage'
import { computed, defineAsyncComponent, nextTick, onBeforeUnmount, onMounted, ref, watch } from 'vue'
import {
  entityKinds, itemKinds, listEntities, relationshipError, type Endpoint, type Entity, type NamedEndpoint,
} from './relationships'
import {
  memoryTypeLabels, type MemoryType, timelineEntries, type EntryKind, type TimelineItem, type TimelineQuery,
} from './workspace'

const props = withDefaults(defineProps<{
  initialEntityId?: string | null
  hideGraph?: boolean
}>(), {
  initialEntityId: null,
  hideGraph: false,
})
const emit = defineEmits<{ close: []; openEntry: [id: string] }>()

const RelationGraph = defineAsyncComponent(() => import('./RelationGraph.vue'))

type TimelineFilters = Omit<TimelineQuery, 'offset'>

const showPage = useWorkspacePage('timeline')
const dialog = ref<HTMLDialogElement | null>(null)
const dateToInput = ref<HTMLInputElement | null>(null)

const entityId = ref(props.initialEntityId ?? '')
const memoryType = ref<MemoryType | ''>('')
const advanced = ref(false)
const kind = ref<EntryKind | 'all'>('all')
const eventKeyword = ref('')
const interestTag = ref('')
const categoryName = ref('')
const dateFrom = ref('')
const dateTo = ref('')
const shortcutYear = ref('')
const shortcutMonth = ref('')

const entities = ref<Entity[]>([])
const selectedEntity = computed(() => entities.value.find((item) => item.id === entityId.value) ?? null)
const graphOrigin = ref<NamedEndpoint | null>(null)
const entityLoading = ref(false)
const entityError = ref('')
const items = ref<TimelineItem[]>([])
const nextOffset = ref<number | null>(null)
const applied = ref<TimelineFilters | null>(null)
const busy = ref(false)
const pageError = ref('')
const rangeError = ref('')

const entryKinds: EntryKind[] = ['note', 'journal', 'memory']
const hasAppliedFilters = computed(() => Boolean(
  applied.value &&
  (
    applied.value.memory_type || applied.value.kind || applied.value.entity_id ||
    applied.value.date_from || applied.value.date_to || applied.value.q ||
    applied.value.tag || applied.value.category
  ),
))
const entityUnavailable = computed(() => !entityLoading.value && !entities.value.length && Boolean(entityError.value))

let entityRequest = 0
let pageRequest = 0

function entityLabel(item: Entity): string {
  return `${item.name} · ${entityKinds[item.kind]} · ${item.id.slice(-8)}`
}

function entityOrigin(item: Entity): NamedEndpoint {
  return { kind: 'entity', id: item.id, label: item.name, item_kind: item.kind }
}

function itemOrigin(item: TimelineItem): NamedEndpoint {
  return { kind: 'entry', id: item.id, label: item.title || '未命名条目', item_kind: item.kind }
}

function openEntityGraph(): void {
  if (selectedEntity.value) graphOrigin.value = entityOrigin(selectedEntity.value)
}

function openItemGraph(item: TimelineItem): void {
  graphOrigin.value = itemOrigin(item)
}

function openGraphEndpoint(endpoint: Endpoint): void {
  if (endpoint.kind === 'entry') {
    graphOrigin.value = null
    openEntry(endpoint.id)
    return
  }
  graphOrigin.value = null
  entityId.value = endpoint.id
  if (!entities.value.some((item) => item.id === endpoint.id)) void loadEntities()
  applyFilters()
}

function dateSourceLabel(item: TimelineItem): string {
  return item.date_source === 'event' ? '事件日期' : '创建日期（UTC）'
}

function currentQuery(): TimelineFilters {
  return {
    kind: kind.value === 'all' ? null : kind.value,
    memory_type: kind.value === 'memory' ? memoryType.value || null : null,
    entity_id: entityId.value || null,
    date_from: dateFrom.value || null,
    date_to: dateTo.value || null,
    q: eventKeyword.value.trim() || null,
    tag: interestTag.value.trim() || null,
    category: categoryName.value.trim() || null,
  }
}

function daysInMonth(year: number, month: number): number {
  if (month === 2) {
    const leap = year % 4 === 0 && (year % 100 !== 0 || year % 400 === 0)
    return leap ? 29 : 28
  }
  return [4, 6, 9, 11].includes(month) ? 30 : 31
}

function shortcutYearValue(): number | null {
  const raw = shortcutYear.value.trim()
  const year = Number(raw)
  if (!/^\d{4}$/.test(raw) || year < 1) {
    rangeError.value = '年份需为 0001 至 9999 的四位数字。'
    return null
  }
  return year
}

function setYearRange(): void {
  const year = shortcutYearValue()
  if (year === null) return
  const value = String(year).padStart(4, '0')
  dateFrom.value = `${value}-01-01`
  dateTo.value = `${value}-12-31`
  rangeError.value = ''
}

function setMonthRange(): void {
  const year = shortcutYearValue()
  if (year === null) return
  const month = Number(shortcutMonth.value)
  if (!Number.isInteger(month) || month < 1 || month > 12) {
    rangeError.value = '请选择 1 至 12 月。'
    return
  }
  const prefix = `${String(year).padStart(4, '0')}-${String(month).padStart(2, '0')}`
  dateFrom.value = `${prefix}-01`
  dateTo.value = `${prefix}-${String(daysInMonth(year, month)).padStart(2, '0')}`
  rangeError.value = ''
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

async function loadFirstPage(query: TimelineFilters): Promise<void> {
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
  eventKeyword.value = ''
  interestTag.value = ''
  categoryName.value = ''
  dateFrom.value = ''
  dateTo.value = ''
  shortcutYear.value = ''
  shortcutMonth.value = ''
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

watch([dateFrom, dateTo, shortcutYear, shortcutMonth], () => {
  if (rangeError.value) rangeError.value = ''
})

onMounted(() => {
  showPage(dialog.value)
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
        <h2 id="timeline-dialog-title">个人时间线</h2>
        <button type="button" class="button" @click="dialog?.close()">关闭</button>
      </header>

      <div class="timeline-layout">
        <form class="timeline-filters" aria-label="时间线筛选" @submit.prevent="applyFilters">
          <div class="timeline-tabs">
            <button type="button" class="button" :aria-pressed="kind === 'all'" @click="resetFilters">全部</button>
            <button v-for="value in entryKinds" :key="value" class="button" type="button" :aria-pressed="kind === value"
              @click="kind = value; memoryType = ''; applyFilters()">{{ itemKinds[value] }}</button>
            <button type="button" class="command-button" :aria-expanded="advanced" @click="advanced = !advanced">
              <NavIcon name="search" />{{ advanced ? '收起筛选' : '更多筛选' }}
            </button>
          </div>
          <div class="timeline-shortcuts" role="group" aria-label="按年份或月份设置日期范围">
            <label class="timeline-field">
              <span>年份</span>
              <input
                v-model.trim="shortcutYear"
                type="text"
                inputmode="numeric"
                maxlength="4"
                autocomplete="off"
                placeholder="如 2026"
                @keydown.enter.prevent="setYearRange"
              />
            </label>
            <label class="timeline-field">
              <span>月份</span>
              <select v-model="shortcutMonth">
                <option value="">选择月份</option>
                <option v-for="month in 12" :key="month" :value="String(month)">{{ month }} 月</option>
              </select>
            </label>
            <div class="timeline-shortcut-actions">
              <button type="button" class="button" @click="setYearRange">设为全年</button>
              <button type="button" class="button" @click="setMonthRange">设为该月</button>
            </div>
          </div>

          <div v-show="advanced" class="timeline-fields">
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
              <span>事件关键词</span>
              <input
                v-model="eventKeyword"
                type="search"
                maxlength="256"
                autocomplete="off"
                placeholder="标题或正文"
              />
            </label>
            <label class="timeline-field">
              <span>兴趣标签</span>
              <input
                v-model="interestTag"
                type="text"
                maxlength="64"
                autocomplete="off"
                placeholder="精确标签"
              />
            </label>
            <label class="timeline-field">
              <span>分类</span>
              <input
                v-model="categoryName"
                type="text"
                maxlength="100"
                autocomplete="off"
                placeholder="主或附加分类"
              />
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

          <div v-show="advanced" class="timeline-actions">
            <button type="submit" class="button button--primary" :disabled="busy">应用</button>
            <button type="button" class="button" :disabled="busy" @click="resetFilters">清空</button>
            <button
              v-if="!hideGraph"
              type="button"
              class="button"
              :disabled="busy || !selectedEntity"
              @click="openEntityGraph"
            >
              查看实体图谱
            </button>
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
                <span class="timeline-text"><NavIcon :name="item.kind" />
                  <span class="timeline-title">{{ item.title || '未命名条目' }}</span>
                  <span class="timeline-meta">
                    <span>{{ dateSourceLabel(item) }}</span>
                    <span>{{ item.memory_type ? memoryTypeLabels[item.memory_type] + '记忆' : itemKinds[item.kind] }}</span>
                    <span v-if="item.private">私密</span>
                  </span>
                </span>
              </button>
              <button
                v-if="!hideGraph"
                type="button"
                class="button timeline-graph"
                :aria-label="`查看${item.title || '未命名条目'}的知识图谱`"
                @click="openItemGraph(item)"
              >
                图谱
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

    <RelationGraph
      v-if="graphOrigin && !hideGraph"
      :origin="graphOrigin"
      :hide-timeline="true"
      @close="graphOrigin = null"
      @open="openGraphEndpoint"
    />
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
.timeline-fields,
.timeline-shortcuts {
  display: flex;
  flex-wrap: wrap;
  align-items: end;
  gap: .55rem .75rem;
}
.timeline-tabs { display: flex; flex-wrap: wrap; gap: 8px; margin: 0 0 10px; }
.timeline-text > svg { float: left; width: 34px; height: 34px; padding: 8px; border-radius: 10px; margin-right: 12px; background: var(--active); color: var(--accent); }
.timeline-shortcuts { margin-bottom: .55rem; }
.timeline-shortcuts .timeline-field { flex: 0 1 8rem; }
.timeline-shortcut-actions {
  display: flex;
  flex-wrap: wrap;
  align-items: end;
  gap: .4rem;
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
  border: 1px solid var(--border);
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
.timeline-list > li {
  display: flex;
  align-items: center;
  gap: .45rem;
}
.timeline-list > li .timeline-row { flex: 1; min-width: 0; }
.timeline-graph { flex: none; font-size: 12px; }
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
  .timeline-fields,
  .timeline-shortcuts { display: grid; grid-template-columns: repeat(2, minmax(0, 1fr)); }
  .timeline-shortcuts .timeline-field { flex: none; }
  .timeline-shortcut-actions { grid-column: 1 / -1; }
  .timeline-results { overflow: visible; }
  .timeline-row { grid-template-columns: minmax(0, 1fr); gap: .2rem; }
}
</style>
