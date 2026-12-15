<script setup lang="ts">
import { computed, onMounted, ref, watch } from 'vue'
import NavIcon from './NavIcon.vue'
import {
  entryDisplayTitle,
  entryTypeLabel,
  memoryTypeLabels,
  pendingReviews,
  reviewReports,
  timelineEntries,
  type EntrySummary,
  type ReviewReport,
  type TimelineItem,
} from './workspace'
import {
  itemKinds,
  listRelations,
  relationTypes,
  type NamedEndpoint,
  type Relation,
} from './relationships'

type RevisitTab = 'time' | 'memory' | 'relations' | 'review'

const props = defineProps<{
  entries: EntrySummary[]
  ready: boolean
  currentEntry: EntrySummary | null
  initialTab?: RevisitTab
  inline?: boolean
}>()

const emit = defineEmits<{
  close: []
  openEntry: [id: string]
  memoryReview: []
  timeline: []
  graph: []
  reports: []
  newMemory: []
}>()

const dialog = ref<HTMLDialogElement | null>(null)
const activeTab = ref<RevisitTab>(props.initialTab ?? 'time')
const timeKind = ref<'all' | 'journal' | 'note' | 'memory'>('all')
const timeline = ref<TimelineItem[]>([])
const timelineBusy = ref(false)
const timelineError = ref('')
const pendingCount = ref<number | null>(null)
const pendingError = ref('')
const relationRows = ref<Relation[]>([])
const relationBusy = ref(false)
const relationError = ref('')
const report = ref<ReviewReport | null>(null)
const reportBusy = ref(false)
const reportError = ref('')
let timelineRequest = 0
let relationRequest = 0
let reportRequest = 0

const memories = computed(() =>
  props.entries
    .filter(entry => entry.kind === 'memory')
    .sort((left, right) =>
      (right.event_date || right.updated_at).localeCompare(left.event_date || left.updated_at),
    ),
)
const currentNamed = computed<NamedEndpoint | null>(() => {
  const current = props.currentEntry
  if (!current) return null
  return {
    kind: 'entry',
    id: current.id,
    label: entryDisplayTitle(current),
    item_kind: current.kind,
  }
})
const year = new Date().getFullYear()
const reportRange = currentWeekRange()

function formatLocalDate(value: Date): string {
  return `${value.getFullYear()}-${String(value.getMonth() + 1).padStart(2, '0')}-${String(value.getDate()).padStart(2, '0')}`
}

function currentWeekRange() {
  const today = new Date()
  today.setHours(12, 0, 0, 0)
  const day = (today.getDay() + 6) % 7
  const start = new Date(today)
  start.setDate(today.getDate() - day)
  const end = new Date(start)
  end.setDate(start.getDate() + 6)
  return { from: formatLocalDate(start), to: formatLocalDate(end) }
}

function shortDate(value: string): string {
  const date = new Date(value)
  if (Number.isNaN(date.getTime())) return value
  return new Intl.DateTimeFormat('zh-CN', { month: 'long', day: 'numeric' }).format(date)
}

async function loadTimeline(): Promise<void> {
  if (!props.ready) return
  const ticket = ++timelineRequest
  timelineBusy.value = true
  timelineError.value = ''
  try {
    const page = await timelineEntries({
      q: null,
      tag: null,
      category: null,
      memory_type: null,
      kind: timeKind.value === 'all' ? null : timeKind.value,
      entity_id: null,
      date_from: null,
      date_to: null,
      offset: 0,
    })
    if (ticket === timelineRequest) timeline.value = page.results.slice(0, 40)
  } catch {
    if (ticket === timelineRequest) timelineError.value = '时间线暂时无法读取。'
  } finally {
    if (ticket === timelineRequest) timelineBusy.value = false
  }
}

async function loadPending(): Promise<void> {
  if (!props.ready) return
  pendingError.value = ''
  try {
    pendingCount.value = (await pendingReviews()).length
  } catch {
    pendingCount.value = null
    pendingError.value = '待确认记忆暂时无法读取。'
  }
}

async function loadRelations(): Promise<void> {
  const origin = currentNamed.value
  if (!props.ready || !origin) {
    relationRows.value = []
    return
  }
  const ticket = ++relationRequest
  relationBusy.value = true
  relationError.value = ''
  try {
    const rows = await listRelations({ kind: origin.kind, id: origin.id })
    if (ticket === relationRequest) relationRows.value = rows
  } catch {
    if (ticket === relationRequest) relationError.value = '当前记录的关系暂时无法读取。'
  } finally {
    if (ticket === relationRequest) relationBusy.value = false
  }
}

async function loadReport(): Promise<void> {
  if (!props.ready) return
  const ticket = ++reportRequest
  reportBusy.value = true
  reportError.value = ''
  try {
    const next = await reviewReports({
      date_from: reportRange.from,
      date_to: reportRange.to,
      action: 'view',
    })
    if (ticket === reportRequest) report.value = next
  } catch {
    if (ticket === reportRequest) reportError.value = '本周回顾暂时无法读取。'
  } finally {
    if (ticket === reportRequest) reportBusy.value = false
  }
}

function loadTab(tab: RevisitTab): void {
  if (tab === 'time') void loadTimeline()
  else if (tab === 'relations') void loadRelations()
  else if (tab === 'review') void loadReport()
  else if (tab === 'memory' && pendingCount.value === null) void loadPending()
}

function selectTab(tab: RevisitTab): void {
  activeTab.value = tab
  loadTab(tab)
}

function close(): void {
  if (props.inline) {
    emit('close')
    return
  }
  dialog.value?.close()
}

function handleClose(): void {
  emit('close')
}

function openEntry(id: string): void {
  if (!props.inline) dialog.value?.close()
  emit('openEntry', id)
}

function openDetailed(action: 'memoryReview' | 'timeline' | 'graph' | 'reports' | 'newMemory'): void {
  if (!props.inline) dialog.value?.close()
  if (action === 'memoryReview') emit('memoryReview')
  else if (action === 'timeline') emit('timeline')
  else if (action === 'graph') emit('graph')
  else if (action === 'reports') emit('reports')
  else emit('newMemory')
}

watch(timeKind, () => loadTimeline())
watch(() => props.initialTab, (tab) => {
  if (tab && tab !== activeTab.value) {
    activeTab.value = tab
    loadTab(tab)
  }
})
watch(() => props.currentEntry?.id, () => {
  if (activeTab.value === 'relations') void loadRelations()
})

onMounted(() => {
  if (!props.inline && dialog.value && !dialog.value.open) dialog.value.showModal()
  loadTab(activeTab.value)
  void loadPending()
})
</script>

<template>
  <Teleport to="body" :disabled="inline">
    <component
      :is="inline ? 'section' : 'dialog'"
      ref="dialog"
      :class="inline ? 'revisit-inline' : 'confirmation-dialog revisit-dialog'"
      aria-labelledby="revisit-title"
      @close="handleClose"
    >
      <header class="dialog__header">
        <h2 id="revisit-title">回望</h2>
        <span class="revisit-subtitle">时间、记忆、关系与回顾</span>
        <button type="button" class="button" @click="close">{{ inline ? '返回日记' : '关闭' }}</button>
      </header>

      <div class="revisit-layout">
        <aside class="revisit-nav">
          <p class="revisit-year">{{ year }}</p>
          <div role="tablist" aria-label="回望分类" class="revisit-tabs">
            <button type="button" role="tab" :aria-selected="activeTab === 'time'" @click="selectTab('time')">
              <NavIcon name="timeline" />时间
            </button>
            <button type="button" role="tab" :aria-selected="activeTab === 'memory'" @click="selectTab('memory')">
              <NavIcon name="memory" />记忆
            </button>
            <button type="button" role="tab" :aria-selected="activeTab === 'relations'" @click="selectTab('relations')">
              <NavIcon name="graph" />关系
            </button>
            <button type="button" role="tab" :aria-selected="activeTab === 'review'" @click="selectTab('review')">
              <NavIcon name="reports" />回顾
            </button>
          </div>
          <figure class="revisit-art">
            <img src="./art/annual.webp" alt="" />
            <figcaption>山水之间 · 年度手记</figcaption>
          </figure>
          <p class="revisit-note">回望只读取现有资料与审核结果。正式记忆仍需确认，AI 不会修改原文。</p>
        </aside>

        <section v-if="activeTab === 'time'" class="revisit-content" role="tabpanel">
          <header class="revisit-intro">
            <p class="kicker">Time</p>
            <h3>沿事件日期往回看</h3>
            <p>显式事件日期优先；没有事件日期时，以记录日期回退并标明来源。</p>
          </header>
          <div class="revisit-filters" role="group" aria-label="时间线类型">
            <button type="button" :aria-pressed="timeKind === 'all'" @click="timeKind = 'all'">全部</button>
            <button type="button" :aria-pressed="timeKind === 'journal'" @click="timeKind = 'journal'">日记</button>
            <button type="button" :aria-pressed="timeKind === 'note'" @click="timeKind = 'note'">知识库</button>
            <button type="button" :aria-pressed="timeKind === 'memory'" @click="timeKind = 'memory'">记忆</button>
          </div>
          <p v-if="timelineBusy" class="revisit-status" role="status">正在读取时间线…</p>
          <div v-else-if="timelineError" class="revisit-error" role="alert">
            <p>{{ timelineError }}</p><button type="button" @click="loadTimeline">重试</button>
          </div>
          <p v-else-if="!timeline.length" class="revisit-empty">时间线暂无条目。</p>
          <ol v-else class="revisit-timeline">
            <li v-for="item in timeline" :key="item.id">
              <time :datetime="item.timeline_date">{{ shortDate(item.timeline_date) }}</time>
              <button type="button" @click="openEntry(item.id)">
                <span><NavIcon :name="item.kind" />{{ entryDisplayTitle(item) }}</span>
                <small>{{ item.date_source === 'event' ? '事件日期' : '记录日期' }} · {{ entryTypeLabel(item) }}<template v-if="item.private"> · 私密</template></small>
              </button>
            </li>
          </ol>
          <button type="button" class="revisit-detail-link" @click="openDetailed('timeline')">打开完整时间线筛选</button>
        </section>

        <section v-else-if="activeTab === 'memory'" class="revisit-content" role="tabpanel">
          <header class="revisit-intro">
            <p class="kicker">Memory</p>
            <h3>留下并延续的长期记忆</h3>
            <p>已保存记忆按事件日期排列；候选、冲突、锁定和遗忘仍由原有审核流程处理。</p>
          </header>
          <div class="revisit-memory-summary">
            <div><strong>{{ memories.length }}</strong><span>已保存记忆</span></div>
            <div><strong>{{ pendingCount ?? '—' }}</strong><span>待确认候选</span></div>
            <button type="button" @click="emit('newMemory')">新建记忆</button>
            <button type="button" @click="openDetailed('memoryReview')">审核候选</button>
          </div>
          <p v-if="pendingError" class="revisit-error" role="alert">{{ pendingError }}</p>
          <p v-if="!memories.length" class="revisit-empty">还没有正式记忆。可以从日记或资料中生成候选，也可以新建一条记忆。</p>
          <div v-else class="revisit-memory-grid">
            <button v-for="memory in memories.slice(0, 30)" :key="memory.id" type="button" @click="openEntry(memory.id)">
              <span class="revisit-memory-type">{{ memory.memory_type ? memoryTypeLabels[memory.memory_type] : '未标注类型' }}</span>
              <strong>{{ entryDisplayTitle(memory) }}</strong>
              <small>{{ memory.event_date || shortDate(memory.updated_at) }}<template v-if="memory.private"> · 私密</template></small>
              <span class="revisit-memory-tags"><i v-for="tag in memory.tags.slice(0, 3)" :key="tag"># {{ tag }}</i></span>
            </button>
          </div>
        </section>

        <section v-else-if="activeTab === 'relations'" class="revisit-content" role="tabpanel">
          <header class="revisit-intro">
            <p class="kicker">Connections</p>
            <h3>当前记录与人物、主题和资料相连</h3>
            <p>{{ currentNamed ? `正在查看「${currentNamed.label}」的一层关系。` : '从一条日记或资料打开回望，可直接查看它的关系。' }}</p>
          </header>
          <div class="revisit-relation-actions">
            <button type="button" @click="openDetailed('graph')">打开完整关系图谱</button>
          </div>
          <p v-if="!currentNamed" class="revisit-empty">当前没有选中的条目。可先打开一篇日记或资料，或进入完整图谱选择节点。</p>
          <p v-else-if="relationBusy" class="revisit-status" role="status">正在读取关系…</p>
          <div v-else-if="relationError" class="revisit-error" role="alert">
            <p>{{ relationError }}</p><button type="button" @click="loadRelations">重试</button>
          </div>
          <p v-else-if="!relationRows.length" class="revisit-empty">当前记录暂无可见关系。</p>
          <ul v-else class="revisit-relations">
            <li v-for="relation in relationRows" :key="relation.id">
              <NavIcon :name="relation.from.id === currentEntry?.id ? relation.to.item_kind : relation.from.item_kind" />
              <span>
                <strong>{{ relation.from.id === currentEntry?.id ? relation.to.label : relation.from.label }}</strong>
                <small>{{ relationTypes[relation.type] }} · {{ itemKinds[relation.from.id === currentEntry?.id ? relation.to.item_kind : relation.from.item_kind] }}</small>
                <em v-if="relation.description">{{ relation.description }}</em>
              </span>
            </li>
          </ul>
        </section>

        <section v-else class="revisit-content" role="tabpanel">
          <header class="revisit-intro">
            <p class="kicker">Weekly note</p>
            <h3>本周回望</h3>
            <p>{{ reportRange.from }} 至 {{ reportRange.to }} · 依据已授权的整理结果和现有原文。</p>
          </header>
          <p v-if="reportBusy" class="revisit-status" role="status">正在汇总本周回顾…</p>
          <div v-else-if="reportError" class="revisit-error" role="alert">
            <p>{{ reportError }}</p><button type="button" @click="loadReport">重试</button>
          </div>
          <template v-else-if="report">
            <div class="revisit-review-summary">
              <strong>{{ report.total }}</strong><span>条整理发现</span>
              <small>{{ report.status === 'saved' ? '已保存' : report.status === 'ignored' ? '已忽略' : '待查看' }}</small>
            </div>
            <div v-if="report.topics.length" class="revisit-topics">
              <span v-for="topic in report.topics.slice(0, 8)" :key="topic.name">{{ topic.name }} <b>{{ topic.count }}</b></span>
            </div>
            <p v-else class="revisit-empty">本周暂无主题汇总。开启自动整理后，这里会显示真实主题和条数。</p>
            <ul v-if="report.items.length" class="revisit-review-items">
              <li v-for="item in report.items.slice(0, 12)" :key="`${item.entry_id}-${item.version}`">
                <button type="button" @click="openEntry(item.entry_id)">
                  <span>{{ shortDate(item.day) }}</span>
                  <strong>{{ item.title }}</strong>
                  <small>{{ item.summary }}</small>
                </button>
              </li>
            </ul>
          </template>
          <button type="button" class="revisit-detail-link" @click="openDetailed('reports')">打开完整回顾与范围筛选</button>
        </section>
      </div>
    </component>
  </Teleport>
</template>

<style scoped>
.revisit-dialog {
  width: min(1080px, calc(100vw - 2rem));
  height: min(760px, calc(100dvh - 2rem));
  max-height: none;
  overflow: hidden;
}
.revisit-dialog[open] { display: flex; flex-direction: column; }
.dialog__header { flex: none; }
.revisit-subtitle { margin-right: auto; color: var(--muted); font-size: 11px; }
.revisit-layout {
  display: grid;
  min-height: 0;
  flex: 1;
  grid-template-columns: 218px minmax(0, 1fr);
}
.revisit-nav {
  display: flex;
  min-height: 0;
  flex-direction: column;
  padding: 20px 12px 16px;
  border-right: 1px solid var(--line);
  background: var(--panel);
}
.revisit-year { margin: 0 10px 17px; color: var(--warm); font: 500 30px/1 var(--serif); letter-spacing: .05em; }
.revisit-tabs { display: grid; gap: 4px; }
.revisit-tabs button {
  display: flex;
  min-height: 39px;
  align-items: center;
  gap: 9px;
  padding: 7px 10px;
  border: 1px solid transparent;
  border-radius: 8px;
  background: transparent;
  color: var(--muted);
  text-align: left;
}
.revisit-tabs button:hover { background: color-mix(in srgb, var(--paper) 58%, transparent); }
.revisit-tabs button[aria-selected="true"] {
  border-color: var(--line);
  background: var(--paper);
  color: var(--accent);
  box-shadow: var(--shadow-sm);
  font-weight: 650;
}
.revisit-art {
  position: relative;
  height: 120px;
  flex: none;
  overflow: hidden;
  margin: 20px 0 0;
  border: 1px solid var(--line);
  border-radius: 10px;
}
.revisit-art img { width: 100%; height: 100%; object-fit: cover; filter: var(--art-filter); }
.revisit-art figcaption {
  position: absolute;
  inset: auto 0 0;
  padding: 20px 9px 7px;
  background: linear-gradient(transparent, rgb(28 28 24 / 55%));
  color: #fffaf0;
  font-size: 11px;
}
.revisit-note { margin: auto 8px 0; padding-top: 12px; border-top: 1px solid var(--line); color: var(--faint); font-size: 11px; line-height: 1.6; }
.revisit-content { min-height: 0; overflow: auto; padding: 28px clamp(24px, 4vw, 58px) 36px; }
.revisit-intro { max-width: 680px; margin-bottom: 22px; }
.revisit-intro h3 { margin: 4px 0 8px; font: 500 clamp(26px, 3vw, 36px)/1.35 var(--serif); }
.revisit-intro p:not(.kicker) { margin: 0; color: var(--muted); font: 13px/1.75 var(--serif); }
.revisit-filters, .revisit-relation-actions, .revisit-memory-summary, .revisit-topics { display: flex; flex-wrap: wrap; align-items: center; gap: 7px; }
.revisit-filters { margin-bottom: 16px; }
.revisit-filters button, .revisit-relation-actions button, .revisit-memory-summary button, .revisit-detail-link {
  min-height: 31px;
  padding: 5px 10px;
  border: 1px solid var(--line);
  border-radius: 8px;
  background: var(--paper);
  color: var(--muted);
  font-size: 11px;
}
.revisit-filters button[aria-pressed="true"] { border-color: var(--accent); background: var(--active); color: var(--accent); font-weight: 650; }
.revisit-detail-link { margin-top: 18px; color: var(--accent); }
.revisit-timeline, .revisit-relations, .revisit-review-items { display: grid; gap: 0; margin: 0; padding: 0; list-style: none; }
.revisit-timeline { position: relative; margin-left: 7px; padding-left: 24px; border-left: 1px solid var(--line-strong); }
.revisit-timeline li { position: relative; display: grid; grid-template-columns: 82px minmax(0, 1fr); gap: 12px; padding-bottom: 18px; }
.revisit-timeline li::before {
  position: absolute;
  top: 6px;
  left: -29px;
  width: 9px;
  height: 9px;
  border: 2px solid var(--paper);
  border-radius: 50%;
  background: var(--warm);
  box-shadow: 0 0 0 1px var(--warm);
  content: "";
}
.revisit-timeline time { color: var(--faint); font-size: 11px; }
.revisit-timeline button, .revisit-review-items button, .revisit-memory-grid button, .revisit-relations li {
  border: 0;
  background: transparent;
  color: var(--text);
  text-align: left;
}
.revisit-timeline button > span { display: flex; align-items: center; gap: 7px; font: 600 14px/1.5 var(--serif); }
.revisit-timeline small, .revisit-memory-grid small, .revisit-relations small, .revisit-review-items small { display: block; margin-top: 3px; color: var(--faint); font-size: 11px; }
.revisit-memory-summary { margin-bottom: 16px; }
.revisit-memory-summary > div { display: grid; min-width: 74px; }
.revisit-memory-summary strong { color: var(--accent); font: 500 24px/1.1 var(--serif); }
.revisit-memory-summary span { color: var(--muted); font-size: 11px; }
.revisit-memory-grid { display: grid; grid-template-columns: repeat(2, minmax(0, 1fr)); gap: 9px; }
.revisit-memory-grid button { display: grid; min-width: 0; gap: 5px; padding: 13px; border: 1px solid var(--line); border-radius: 10px; background: var(--panel); }
.revisit-memory-grid button:hover { border-color: color-mix(in srgb, var(--accent) 28%, var(--line)); background: var(--paper); }
.revisit-memory-grid strong { overflow: hidden; font: 600 14px/1.45 var(--serif); text-overflow: ellipsis; white-space: nowrap; }
.revisit-memory-type { justify-self: start; padding: 2px 7px; border-radius: 99px; background: var(--active); color: var(--accent); font-size: 11px; }
.revisit-memory-tags { display: flex; flex-wrap: wrap; gap: 4px; }
.revisit-memory-tags i { color: var(--faint); font-size: 11px; font-style: normal; }
.revisit-relations li { display: grid; grid-template-columns: 30px minmax(0, 1fr); gap: 9px; padding: 11px 0; border-bottom: 1px solid var(--line); }
.revisit-relations strong { display: block; font: 600 14px/1.45 var(--serif); }
.revisit-relations em { display: block; margin-top: 4px; color: var(--muted); font-size: 11px; font-style: normal; line-height: 1.6; }
.revisit-review-summary { display: flex; align-items: baseline; gap: 8px; margin-bottom: 13px; }
.revisit-review-summary strong { color: var(--accent); font: 500 32px/1 var(--serif); }
.revisit-review-summary span { color: var(--muted); font-size: 11px; }
.revisit-review-summary small { margin-left: auto; color: var(--warm); font-size: 11px; }
.revisit-topics { margin-bottom: 16px; }
.revisit-topics span { padding: 4px 9px; border-radius: 99px; background: var(--panel); color: var(--muted); font-size: 11px; }
.revisit-topics b { color: var(--accent); }
.revisit-review-items li + li { border-top: 1px solid var(--line); }
.revisit-review-items button { width: 100%; padding: 11px 0; }
.revisit-review-items button > span { display: block; color: var(--warm); font-size: 11px; }
.revisit-review-items strong { display: block; margin-top: 2px; font: 600 14px/1.45 var(--serif); }
.revisit-status, .revisit-empty { color: var(--muted); font-size: 11px; }
.revisit-error { padding: 10px 12px; border: 1px solid var(--error-line); border-radius: 9px; background: var(--error-bg); color: var(--error); font-size: 11px; }
.revisit-error p { margin: 0 0 7px; }
.revisit-error button { border: 0; background: transparent; color: var(--error); text-decoration: underline; }
@media (max-width: 760px) {
  .revisit-dialog { width: calc(100vw - 1rem); height: calc(100dvh - 1rem); }
  .revisit-layout { grid-template-columns: 1fr; grid-template-rows: auto minmax(0, 1fr); }
  .revisit-nav { padding: 10px; border-right: 0; border-bottom: 1px solid var(--line); }
  .revisit-year, .revisit-note, .revisit-art { display: none; }
  .revisit-tabs { display: flex; overflow-x: auto; }
  .revisit-tabs button { flex: none; }
  .revisit-content { padding: 20px 16px 30px; }
  .revisit-memory-grid { grid-template-columns: 1fr; }
}
.revisit-inline {
  display: flex;
  flex-direction: column;
  width: 100%;
  height: 100%;
  min-height: 0;
  background: var(--paper, var(--surface));
}
.revisit-inline .dialog__header {
  flex: none;
  border-bottom: 1px solid var(--line);
}
.revisit-inline .revisit-layout {
  flex: 1;
  min-height: 0;
}
</style>
