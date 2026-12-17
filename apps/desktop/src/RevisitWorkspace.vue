<script setup lang="ts">
import { onMounted, ref, watch } from 'vue'
import NavIcon from './NavIcon.vue'
import {
  loadEventTimelines,
  loadPeriodAnalyses,
  type EntrySummary,
  type EventTimeline,
  type PeriodAnalysis,
} from './workspace'

type RevisitTab = 'review' | 'time'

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
  timeline: []
  reports: []
}>()

const dialog = ref<HTMLDialogElement | null>(null)
const activeTab = ref<RevisitTab>(props.initialTab ?? 'review')
const timelines = ref<EventTimeline[]>([])
const timelineBusy = ref(false)
const timelineError = ref('')
const analyses = ref<PeriodAnalysis[]>([])
const analysesBusy = ref(false)
const analysesError = ref('')
let timelineRequest = 0
let analysesRequest = 0

const year = new Date().getFullYear()

async function loadTimelines(): Promise<void> {
  if (!props.ready) return
  const ticket = ++timelineRequest
  timelineBusy.value = true
  timelineError.value = ''
  try {
    const result = await loadEventTimelines()
    if (ticket === timelineRequest) timelines.value = result.timelines
  } catch {
    if (ticket === timelineRequest) timelineError.value = '事件时间线暂时无法读取。'
  } finally {
    if (ticket === timelineRequest) timelineBusy.value = false
  }
}

async function loadAnalyses(): Promise<void> {
  if (!props.ready) return
  const ticket = ++analysesRequest
  analysesBusy.value = true
  analysesError.value = ''
  try {
    const next = await loadPeriodAnalyses()
    if (ticket === analysesRequest) analyses.value = next.analyses
  } catch {
    if (ticket === analysesRequest) analysesError.value = '每周回顾暂时无法读取。'
  } finally {
    if (ticket === analysesRequest) analysesBusy.value = false
  }
}

function loadTab(tab: RevisitTab): void {
  if (tab === 'time') void loadTimelines()
  else void loadAnalyses()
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

function openEntry(id: string | null): void {
  if (!id) return
  if (!props.inline) dialog.value?.close()
  emit('openEntry', id)
}

function openDetailed(action: 'timeline' | 'reports'): void {
  if (!props.inline) dialog.value?.close()
  if (action === 'timeline') emit('timeline')
  else emit('reports')
}

watch(() => props.initialTab, (tab) => {
  if (tab && tab !== activeTab.value) {
    activeTab.value = tab
    loadTab(tab)
  }
})

onMounted(() => {
  if (!props.inline && dialog.value && !dialog.value.open) dialog.value.showModal()
  loadTab(activeTab.value)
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
        <span class="revisit-subtitle">每周回顾与事件时间线</span>
        <button type="button" class="button" @click="close">{{ inline ? '返回日记' : '关闭' }}</button>
      </header>

      <div class="revisit-layout">
        <aside class="revisit-nav">
          <p class="revisit-year">{{ year }}</p>
          <div role="tablist" aria-label="回望分类" class="revisit-tabs">
            <button type="button" role="tab" :aria-selected="activeTab === 'review'" @click="selectTab('review')">
              <NavIcon name="reports" />回顾
            </button>
            <button type="button" role="tab" :aria-selected="activeTab === 'time'" @click="selectTab('time')">
              <NavIcon name="timeline" />时间线
            </button>
          </div>
          <figure class="revisit-art">
            <img src="./art/annual.webp" alt="" />
            <figcaption>山水之间 · 年度手记</figcaption>
          </figure>
          <p class="revisit-note">仅整理普通日记，私密日记不会发送给 AI，也不会修改原文。</p>
        </aside>

        <section v-if="activeTab === 'review'" class="revisit-content" role="tabpanel">
          <header class="revisit-intro">
            <h3>每周日记回顾</h3>
            <p>每隔一周自动汇总普通日记并保存在这里，也可以随时手动生成指定时段的回顾。</p>
          </header>
          <p v-if="analysesBusy" class="revisit-status" role="status">正在读取回顾…</p>
          <div v-else-if="analysesError" class="revisit-error" role="alert">
            <p>{{ analysesError }}</p><button type="button" @click="loadAnalyses">重试</button>
          </div>
          <ul v-else-if="analyses.length" class="revisit-review-items">
            <li v-for="analysis in analyses.slice(0, 20)" :key="analysis.id">
              <button type="button" @click="openDetailed('reports')">
                <span>{{ analysis.start }} 至 {{ analysis.end }} · {{ analysis.automatic ? '自动周回顾' : '手动回顾' }} · {{ analysis.sources.length }} 篇</span>
                <strong>{{ analysis.title }}</strong>
                <small>{{ analysis.body.slice(0, 110) }}{{ analysis.body.length > 110 ? '…' : '' }}</small>
              </button>
            </li>
          </ul>
          <p v-else class="revisit-empty">还没有周回顾。点击下方按钮生成第一份回顾，或等待每周自动整理。</p>
          <button type="button" class="revisit-detail-link" @click="openDetailed('reports')">管理与生成回顾</button>
        </section>

        <section v-else class="revisit-content" role="tabpanel">
          <header class="revisit-intro">
            <h3>事件时间线</h3>
            <p>AI 从普通日记中自动梳理出的多条相关事件脉络，按时间串联经过并保留原文入口。</p>
          </header>
          <p v-if="timelineBusy" class="revisit-status" role="status">正在读取事件时间线…</p>
          <div v-else-if="timelineError" class="revisit-error" role="alert">
            <p>{{ timelineError }}</p><button type="button" @click="loadTimelines">重试</button>
          </div>
          <p v-else-if="!timelines.length" class="revisit-empty">还没有事件时间线。点击下方按钮从日记中整理第一批事件脉络。</p>
          <div v-else class="revisit-thread-list">
            <article v-for="thread in timelines" :key="thread.id" class="revisit-thread-card">
              <header class="revisit-thread-head">
                <strong>{{ thread.title }}</strong>
                <span>{{ thread.start_date || '' }}<template v-if="thread.end_date && thread.end_date !== thread.start_date"> 至 {{ thread.end_date }}</template> · {{ thread.node_count }} 个节点</span>
              </header>
              <p v-if="thread.summary" class="revisit-thread-summary">{{ thread.summary }}</p>
              <ol v-if="thread.nodes.length" class="revisit-timeline">
                <li v-for="node in thread.nodes.slice(-5)" :key="node.id">
                  <time :datetime="node.date">{{ node.date }}</time>
                  <button
                    type="button"
                    :disabled="!node.source_entry_id || !node.source_available"
                    @click="openEntry(node.source_entry_id)"
                  >
                    <span>{{ node.title }}</span>
                    <small v-if="node.detail">{{ node.detail }}</small>
                  </button>
                </li>
              </ol>
            </article>
          </div>
          <button type="button" class="revisit-detail-link" @click="openDetailed('timeline')">打开完整时间线管理</button>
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
.revisit-intro p { margin: 0; color: var(--muted); font: 13px/1.75 var(--serif); }
.revisit-detail-link {
  min-height: 33px;
  margin-top: 18px;
  padding: 6px 12px;
  border: 1px solid var(--line);
  border-radius: 8px;
  background: var(--paper);
  color: var(--accent);
  font-size: 12px;
}
.revisit-thread-list { display: grid; gap: 16px; }
.revisit-thread-card {
  padding: 16px 18px;
  border: 1px solid var(--line);
  border-radius: 12px;
  background: var(--panel);
}
.revisit-thread-head {
  display: flex;
  flex-wrap: wrap;
  align-items: baseline;
  justify-content: space-between;
  gap: 8px;
  margin-bottom: 6px;
}
.revisit-thread-head strong { font: 600 16px/1.4 var(--serif); color: var(--text); }
.revisit-thread-head span { color: var(--warm); font-size: 11px; }
.revisit-thread-summary { margin: 0 0 14px; color: var(--muted); font-size: 12px; line-height: 1.65; }
.revisit-timeline, .revisit-review-items { display: grid; gap: 0; margin: 0; padding: 0; list-style: none; }
.revisit-timeline { position: relative; margin-left: 7px; padding-left: 22px; border-left: 1px solid var(--line-strong); }
.revisit-timeline li { position: relative; display: grid; grid-template-columns: 82px minmax(0, 1fr); gap: 12px; padding-bottom: 12px; }
.revisit-timeline li:last-child { padding-bottom: 0; }
.revisit-timeline li::before {
  position: absolute;
  top: 5px;
  left: -27px;
  width: 9px;
  height: 9px;
  border: 2px solid var(--paper);
  border-radius: 50%;
  background: var(--warm);
  box-shadow: 0 0 0 1px var(--warm);
  content: "";
}
.revisit-timeline time { color: var(--faint); font-size: 11px; }
.revisit-timeline button, .revisit-review-items button {
  border: 0;
  background: transparent;
  color: var(--text);
  text-align: left;
}
.revisit-timeline button:disabled { cursor: default; opacity: 0.85; }
.revisit-timeline button > span { display: block; font: 600 13px/1.5 var(--serif); }
.revisit-timeline small, .revisit-review-items small { display: block; margin-top: 2px; color: var(--muted); font-size: 11px; line-height: 1.55; }
.revisit-review-items li + li { border-top: 1px solid var(--line); }
.revisit-review-items button { width: 100%; padding: 12px 0; }
.revisit-review-items button > span { display: block; color: var(--warm); font-size: 11px; }
.revisit-review-items strong { display: block; margin-top: 2px; font: 600 15px/1.45 var(--serif); }
.revisit-status, .revisit-empty { color: var(--muted); font-size: 12px; }
.revisit-error { padding: 10px 12px; border: 1px solid var(--error-line); border-radius: 9px; background: var(--error-bg); color: var(--error); font-size: 12px; }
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
