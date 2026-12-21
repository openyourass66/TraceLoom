<script setup lang="ts">
import { computed, onMounted, ref } from 'vue'
import { useWorkspacePage } from './workspacePage'
import {
  deleteEventTimeline,
  deleteEventTimelineNode,
  generateEventTimeline,
  isWorkspaceError,
  loadEventTimelines,
  previewEventTimeline,
  saveTimelineSettings,
  updateEventTimeline,
  type EventTimeline,
  type TimelinePreview,
  type TimelineSettings,
} from './workspace'

const emit = defineEmits<{ close: []; openEntry: [id: string] }>()

const showPage = useWorkspacePage('timeline')
const dialog = ref<HTMLDialogElement | null>(null)
const timelines = ref<EventTimeline[]>([])
const settings = ref<TimelineSettings | null>(null)
const selectedId = ref<string | null>(null)
const loading = ref(false)
const error = ref('')
const notice = ref('')

const preset = ref<'week' | 'month' | 'custom'>('week')
const customStart = ref('')
const customEnd = ref('')
const preview = ref<TimelinePreview | null>(null)
const previewOpen = ref(false)
const generating = ref(false)
const savingAuto = ref(false)

const editing = ref(false)
const editTitle = ref('')
const editSummary = ref('')
const savingEdit = ref(false)

const CNY_MICRO_UNIT = 1_000_000

const selected = computed(
  () => timelines.value.find((item) => item.id === selectedId.value) ?? timelines.value[0] ?? null,
)
const autoOn = computed(() => settings.value?.auto ?? true)

function pad(value: number): string {
  return String(value).padStart(2, '0')
}

function isoDate(value: Date): string {
  return `${value.getFullYear()}-${pad(value.getMonth() + 1)}-${pad(value.getDate())}`
}

function today(): string {
  return isoDate(new Date())
}

const range = computed<{ start: string; end: string }>(() => {
  const end = new Date()
  if (preset.value === 'month') {
    return { start: `${end.getFullYear()}-${pad(end.getMonth() + 1)}-01`, end: today() }
  }
  if (preset.value === 'custom') {
    return { start: customStart.value || today(), end: customEnd.value || today() }
  }
  const start = new Date(end)
  start.setDate(start.getDate() - 6)
  return { start: isoDate(start), end: today() }
})

function formatAmount(value: number): string {
  return new Intl.NumberFormat('zh-CN', {
    style: 'currency',
    currency: 'CNY',
    currencyDisplay: 'narrowSymbol',
    minimumFractionDigits: 2,
    maximumFractionDigits: 2,
  }).format(value / CNY_MICRO_UNIT)
}

function reason(cause: unknown): string {
  if (isWorkspaceError(cause, 'SUMMARY_BUDGET_EXCEEDED')) return '可用额度不足，请在「设置 → 模型与预算」调整预算后重试。'
  if (isWorkspaceError(cause, 'SUMMARY_CLOUD_CONFIG_UNAVAILABLE')) return '尚未配置模型，请前往「设置 → AI 与模型」配置。'
  if (isWorkspaceError(cause, 'TIMELINE_INVALID_RESPONSE')) return '模型返回的时间线内容无法解析，请稍后重试。'
  if (isWorkspaceError(cause, 'TIMELINE_SOURCES_CHANGED')) return '所选时间段内的日记刚刚有变化，请重新预览。'
  if (isWorkspaceError(cause, 'TIMELINE_NO_ENTRIES')) return '这段时间没有可整理的普通日记。'
  if (isWorkspaceError(cause, 'SUMMARY_UNCERTAIN')) return '这次请求是否已扣费无法确认，请稍后刷新预算再重试。'
  return cause instanceof Error ? cause.message : '操作失败，请稍后重试。'
}

async function load(): Promise<void> {
  loading.value = true
  error.value = ''
  try {
    const result = await loadEventTimelines()
    timelines.value = result.timelines
    settings.value = result.settings
    if (selectedId.value && !result.timelines.some((t) => t.id === selectedId.value)) {
      selectedId.value = result.timelines[0]?.id ?? null
    } else if (!selectedId.value && result.timelines.length > 0) {
      selectedId.value = result.timelines[0].id
    }
  } catch (cause) {
    error.value = reason(cause)
  } finally {
    loading.value = false
  }
}

async function toggleAuto(): Promise<void> {
  if (savingAuto.value) return
  savingAuto.value = true
  error.value = ''
  try {
    const res = await saveTimelineSettings(!autoOn.value)
    settings.value = res.settings
    notice.value = res.settings.auto ? '已开启每周自动整理时间线。' : '已暂停每周自动整理时间线。'
  } catch (cause) {
    error.value = reason(cause)
  } finally {
    savingAuto.value = false
  }
}

async function runPreview(): Promise<void> {
  error.value = ''
  notice.value = ''
  try {
    preview.value = await previewEventTimeline(range.value.start, range.value.end)
    previewOpen.value = true
  } catch (cause) {
    error.value = reason(cause)
  }
}

async function confirmGenerate(): Promise<void> {
  if (generating.value) return
  generating.value = true
  error.value = ''
  notice.value = ''
  try {
    const res = await generateEventTimeline(range.value.start, range.value.end)
    timelines.value = res.timelines
    settings.value = res.settings
    previewOpen.value = false
    preview.value = null
    if (!selectedId.value && res.timelines.length > 0) selectedId.value = res.timelines[0].id
    const { created_timelines, updated_timelines, added_nodes } = res.result
    notice.value =
      added_nodes > 0
        ? `整理完成：新增 ${created_timelines} 条时间线、更新 ${updated_timelines} 条，共记录 ${added_nodes} 个事件节点。`
        : '这段日记里没有需要新增的事件节点。'
  } catch (cause) {
    error.value = reason(cause)
  } finally {
    generating.value = false
  }
}

function startEdit(): void {
  if (!selected.value) return
  editTitle.value = selected.value.title
  editSummary.value = selected.value.summary
  editing.value = true
}

async function saveEdit(): Promise<void> {
  if (!selected.value || savingEdit.value || !editTitle.value.trim()) return
  savingEdit.value = true
  error.value = ''
  try {
    await updateEventTimeline(selected.value.id, editTitle.value.trim(), editSummary.value.trim())
    editing.value = false
    await load()
  } catch (cause) {
    error.value = reason(cause)
  } finally {
    savingEdit.value = false
  }
}

async function removeTimeline(id: string): Promise<void> {
  error.value = ''
  try {
    await deleteEventTimeline(id)
    if (selectedId.value === id) selectedId.value = null
    editing.value = false
    await load()
  } catch (cause) {
    error.value = reason(cause)
  }
}

async function removeNode(nodeId: string): Promise<void> {
  error.value = ''
  try {
    await deleteEventTimelineNode(nodeId)
    await load()
  } catch (cause) {
    error.value = reason(cause)
  }
}

function openSource(entryId: string | null): void {
  if (!entryId) return
  emit('openEntry', entryId)
}

function close(): void {
  emit('close')
}

onMounted(() => {
  const end = new Date()
  const start = new Date(end)
  start.setDate(start.getDate() - 6)
  customStart.value = isoDate(start)
  customEnd.value = isoDate(end)
  showPage(dialog.value)
  void load()
})
</script>

<template>
  <Teleport to="body">
    <dialog
      ref="dialog"
      class="confirmation-dialog timeline-dialog"
      aria-labelledby="timeline-page-title"
      @close="close"
    >
    <header class="dialog__header timeline-header">
      <div>
        <h2 id="timeline-page-title">事件时间线</h2>
        <p class="timeline-subtitle">每周自动从普通日记中梳理相关事件，追加到已有脉络或建立新脉络。</p>
      </div>
      <div class="timeline-header-actions">
        <button type="button" class="button" :disabled="savingAuto" @click="toggleAuto">
          {{ autoOn ? '每周自动整理：开' : '每周自动整理：关' }}
        </button>
        <button type="button" class="button" @click="close">返回</button>
      </div>
    </header>

    <div class="timeline-toolbar">
      <div class="timeline-presets" role="group" aria-label="整理范围">
        <button type="button" :aria-pressed="preset === 'week'" @click="preset = 'week'">近一周</button>
        <button type="button" :aria-pressed="preset === 'month'" @click="preset = 'month'">本月</button>
        <button type="button" :aria-pressed="preset === 'custom'" @click="preset = 'custom'">自定义</button>
      </div>
      <div v-if="preset === 'custom'" class="timeline-custom-range">
        <input v-model="customStart" type="date" aria-label="开始日期" />
        <span>至</span>
        <input v-model="customEnd" type="date" aria-label="结束日期" />
      </div>
      <button type="button" class="button button--primary" :disabled="generating" @click="runPreview">
        整理这段日记
      </button>
    </div>

    <p v-if="error" class="timeline-alert timeline-alert--error" role="alert">{{ error }}</p>
    <p v-if="notice" class="timeline-alert timeline-alert--info" role="status">{{ notice }}</p>

    <section v-if="previewOpen && preview" class="timeline-preview">
      <header class="timeline-preview-head">
        <strong>整理预览（{{ preview.start }} 至 {{ preview.end }}）</strong>
        <button type="button" class="button" @click="previewOpen = false">取消</button>
      </header>
      <p>
        将发送 <strong>{{ preview.entry_count }}</strong> 篇普通日记（约 {{ preview.characters }} 字），
        已跳过 <strong>{{ preview.private_count }}</strong> 篇私密日记；
        参考当前 <strong>{{ preview.existing_timeline_count }}</strong> 条已有时间线。
      </p>
      <p v-if="preview.configured" class="timeline-preview-meta">
        模型：{{ preview.model }} · 预估费用约 {{ formatAmount(preview.estimated_microusd) }}
      </p>
      <p v-if="!preview.configured" class="timeline-alert timeline-alert--error">
        尚未配置模型，请前往「设置 → AI 与模型」配置。
      </p>
      <p v-else-if="preview.entry_count === 0" class="timeline-alert timeline-alert--info">
        这段时间没有可整理的普通日记。
      </p>
      <div class="timeline-preview-actions">
        <button
          type="button"
          class="button button--primary"
          :disabled="generating || !preview.configured || preview.entry_count === 0"
          @click="confirmGenerate"
        >
          {{ generating ? '正在整理…' : '确认整理' }}
        </button>
      </div>
    </section>

    <div class="timeline-body">
      <aside class="event-timeline-list">
        <p v-if="loading" class="timeline-empty">正在读取事件时间线…</p>
        <p v-else-if="!timelines.length" class="timeline-empty">
          还没有事件时间线。点击上方「整理这段日记」生成第一批事件脉络。
        </p>
        <ul v-else>
          <li v-for="item in timelines" :key="item.id">
            <button
              type="button"
              :aria-current="selected?.id === item.id ? 'true' : undefined"
              @click="selectedId = item.id; editing = false"
            >
              <strong>{{ item.title }}</strong>
              <small>
                {{ item.node_count }} 个节点
                <template v-if="item.start_date"> · {{ item.start_date }}</template>
              </small>
            </button>
          </li>
        </ul>
      </aside>

      <main class="timeline-detail">
        <template v-if="selected">
          <div v-if="editing" class="timeline-edit-form">
            <label>
              <span>时间线标题</span>
              <input v-model="editTitle" type="text" maxlength="80" />
            </label>
            <label>
              <span>一句话概要</span>
              <textarea v-model="editSummary" rows="2" maxlength="200" />
            </label>
            <div class="timeline-edit-actions">
              <button type="button" class="button button--primary" :disabled="savingEdit" @click="saveEdit">保存</button>
              <button type="button" class="button" @click="editing = false">取消</button>
            </div>
          </div>
          <header v-else class="timeline-detail-head">
            <div>
              <h3>{{ selected.title }}</h3>
              <p v-if="selected.summary">{{ selected.summary }}</p>
            </div>
            <div class="timeline-detail-actions">
              <button type="button" class="button" @click="startEdit">编辑</button>
              <button type="button" class="button" @click="removeTimeline(selected.id)">删除时间线</button>
            </div>
          </header>

          <p v-if="!selected.nodes.length" class="timeline-empty">这条时间线还没有节点。</p>
          <ol v-else class="timeline-rail">
            <li v-for="node in selected.nodes" :key="node.id" class="timeline-node">
              <time :datetime="node.date">{{ node.date }}</time>
              <div class="timeline-node-card">
                <div class="timeline-node-head">
                  <strong>{{ node.title }}</strong>
                  <button type="button" class="timeline-node-remove" @click="removeNode(node.id)">删除</button>
                </div>
                <p v-if="node.detail" class="timeline-node-detail">{{ node.detail }}</p>
                <button
                  v-if="node.source_entry_id && node.source_available"
                  type="button"
                  class="timeline-node-source"
                  @click="openSource(node.source_entry_id)"
                >
                  查看原日记：{{ node.source_title || node.date }}
                </button>
              </div>
            </li>
          </ol>
        </template>
        <p v-else-if="!loading" class="timeline-empty">选择左侧一条时间线查看详情。</p>
      </main>
    </div>
  </dialog>
  </Teleport>
</template>

<style scoped>
.timeline-page,
.timeline-dialog {
  display: flex;
  flex-direction: column;
  height: 100%;
  min-height: 0;
  background: var(--paper, var(--surface));
}
.timeline-dialog {
  width: min(1080px, calc(100vw - 2rem));
  height: min(760px, calc(100dvh - 2rem));
  max-height: none;
  overflow: hidden;
}
.timeline-header {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  justify-content: space-between;
  gap: 12px;
  padding: 16px 22px;
  border-bottom: 1px solid var(--line);
}
.timeline-header h2 { margin: 0; font: 600 18px/1.3 var(--serif); }
.timeline-subtitle { margin: 4px 0 0; color: var(--muted); font-size: 12px; }
.timeline-header-actions { display: flex; flex-wrap: wrap; gap: 8px; }
.timeline-toolbar {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 10px;
  padding: 12px 22px;
  border-bottom: 1px solid var(--line);
  background: var(--panel);
}
.timeline-presets { display: flex; gap: 6px; }
.timeline-presets button {
  min-height: 30px;
  padding: 4px 10px;
  border: 1px solid var(--line);
  border-radius: 7px;
  background: var(--paper);
  color: var(--muted);
  font-size: 12px;
}
.timeline-presets button[aria-pressed="true"] {
  border-color: var(--accent);
  background: var(--active);
  color: var(--accent);
  font-weight: 600;
}
.timeline-custom-range { display: flex; align-items: center; gap: 6px; font-size: 12px; }
.timeline-custom-range input {
  padding: 4px 8px;
  border: 1px solid var(--line);
  border-radius: 6px;
  background: var(--paper);
  color: var(--text);
}
.timeline-alert { margin: 10px 22px 0; padding: 9px 12px; border-radius: 8px; font-size: 12px; }
.timeline-alert--error { border: 1px solid var(--error-line); background: var(--error-bg); color: var(--error); }
.timeline-alert--info { border: 1px solid var(--line); background: var(--panel); color: var(--text); }
.timeline-preview {
  margin: 12px 22px 0;
  padding: 14px 16px;
  border: 1px solid var(--line);
  border-radius: 10px;
  background: var(--panel);
  font-size: 12px;
}
.timeline-preview-head { display: flex; align-items: center; justify-content: space-between; margin-bottom: 8px; }
.timeline-preview p { margin: 4px 0; line-height: 1.6; }
.timeline-preview-meta { color: var(--muted); }
.timeline-preview-actions { margin-top: 10px; display: flex; gap: 8px; }
.timeline-body {
  display: grid;
  flex: 1;
  min-height: 0;
  grid-template-columns: 260px minmax(0, 1fr);
}
.event-timeline-list {
  min-height: 0;
  overflow: auto;
  padding: 14px 12px;
  border-right: 1px solid var(--line);
  background: var(--panel);
}
.event-timeline-list ul { display: grid; gap: 6px; margin: 0; padding: 0; list-style: none; }
.event-timeline-list button {
  width: 100%;
  padding: 10px 12px;
  border: 1px solid transparent;
  border-radius: 9px;
  background: transparent;
  color: var(--text);
  text-align: left;
}
.event-timeline-list button:hover { background: color-mix(in srgb, var(--paper) 65%, transparent); }
.event-timeline-list button[aria-current="true"] {
  border-color: var(--line);
  background: var(--paper);
  color: var(--accent);
  box-shadow: var(--shadow-sm);
}
.event-timeline-list strong { display: block; font: 600 14px/1.4 var(--serif); }
.event-timeline-list small { display: block; margin-top: 3px; color: var(--faint); font-size: 11px; }
.timeline-detail { min-height: 0; overflow: auto; padding: 24px clamp(20px, 4vw, 48px) 36px; }
.timeline-detail-head {
  display: flex;
  flex-wrap: wrap;
  align-items: flex-start;
  justify-content: space-between;
  gap: 12px;
  margin-bottom: 22px;
}
.timeline-detail-head h3 { margin: 0 0 6px; font: 600 22px/1.35 var(--serif); }
.timeline-detail-head p { margin: 0; color: var(--muted); font-size: 13px; line-height: 1.65; }
.timeline-detail-actions { display: flex; gap: 8px; }
.timeline-edit-form { display: grid; gap: 10px; max-width: 560px; margin-bottom: 20px; }
.timeline-edit-form label { display: grid; gap: 4px; font-size: 12px; color: var(--muted); }
.timeline-edit-form input,
.timeline-edit-form textarea {
  padding: 8px 10px;
  border: 1px solid var(--line);
  border-radius: 8px;
  background: var(--panel);
  color: var(--text);
  font: inherit;
}
.timeline-edit-actions { display: flex; gap: 8px; }
.timeline-rail {
  position: relative;
  display: grid;
  gap: 14px;
  margin: 0 0 0 8px;
  padding: 0 0 0 24px;
  border-left: 1px solid var(--line-strong);
  list-style: none;
}
.timeline-node { position: relative; display: grid; grid-template-columns: 88px minmax(0, 1fr); gap: 12px; }
.timeline-node::before {
  position: absolute;
  top: 8px;
  left: -29px;
  width: 9px;
  height: 9px;
  border: 2px solid var(--paper);
  border-radius: 50%;
  background: var(--warm);
  box-shadow: 0 0 0 1px var(--warm);
  content: "";
}
.timeline-node time { padding-top: 4px; color: var(--faint); font-size: 12px; }
.timeline-node-card {
  padding: 12px 14px;
  border: 1px solid var(--line);
  border-radius: 10px;
  background: var(--panel);
}
.timeline-node-head { display: flex; align-items: baseline; justify-content: space-between; gap: 8px; }
.timeline-node-head strong { font: 600 14px/1.45 var(--serif); }
.timeline-node-remove {
  border: 0;
  background: transparent;
  color: var(--faint);
  font-size: 11px;
}
.timeline-node-remove:hover { color: var(--error); }
.timeline-node-detail { margin: 6px 0 0; color: var(--muted); font-size: 12px; line-height: 1.65; }
.timeline-node-source {
  margin-top: 8px;
  padding: 0;
  border: 0;
  background: transparent;
  color: var(--accent);
  font-size: 11px;
  text-decoration: underline;
}
.timeline-empty { color: var(--muted); font-size: 12px; }
@media (max-width: 760px) {
  .timeline-body { grid-template-columns: 1fr; grid-template-rows: auto minmax(0, 1fr); }
  .event-timeline-list { max-height: 180px; border-right: 0; border-bottom: 1px solid var(--line); }
  .timeline-node { grid-template-columns: 1fr; gap: 4px; }
}
</style>
