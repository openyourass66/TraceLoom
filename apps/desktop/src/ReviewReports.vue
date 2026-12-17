<script setup lang="ts">
import { computed, onMounted, ref, watch } from 'vue'
import {
  deletePeriodAnalysis,
  generatePeriodAnalysis,
  isWorkspaceError,
  loadPeriodAnalyses,
  previewPeriodAnalysis,
  saveAnalysisSettings,
  type AnalysisPreview,
  type AnalysisSettings,
  type EntrySummary,
  type PeriodAnalysis,
} from './workspace'

const props = withDefaults(
  defineProps<{ entries: EntrySummary[]; ready: boolean; dialogOnly?: boolean }>(),
  { dialogOnly: false },
)
const emit = defineEmits<{
  'open-entry': [entry: EntrySummary]
  'open-revisit': []
  'open-reports': []
  close: []
}>()

const dialog = ref<HTMLDialogElement | null>(null)
const confirmDeleteDialog = ref<HTMLDialogElement | null>(null)
const deleteTarget = ref<PeriodAnalysis | null>(null)
const deleting = ref(false)
const analyses = ref<PeriodAnalysis[]>([])
const settings = ref<AnalysisSettings | null>(null)
const loading = ref(false)
const error = ref('')
const message = ref('')
const preset = ref<'week' | 'month' | 'custom'>('week')
const customStart = ref('')
const customEnd = ref('')
const preview = ref<AnalysisPreview | null>(null)
const previewOpen = ref(false)
const previewing = ref(false)
const analyzing = ref(false)
const selected = ref<PeriodAnalysis | null>(null)
const savingAuto = ref(false)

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

const autoOn = computed(() => settings.value?.auto ?? true)

function formatDay(value: string): string {
  return /^\d{4}-\d{2}-\d{2}$/.test(value) ? value : value.slice(0, 10)
}

function formatCreated(value: string): string {
  const date = new Date(value)
  if (Number.isNaN(date.getTime())) return value
  return `${date.getFullYear()}-${pad(date.getMonth() + 1)}-${pad(date.getDate())} ${pad(date.getHours())}:${pad(date.getMinutes())}`
}

function reason(cause: unknown): string {
  if (isWorkspaceError(cause, 'SUMMARY_BUDGET_EXCEEDED')) return '可用额度不足，请在「设置 → 模型与预算」调整预算后重试。'
  if (isWorkspaceError(cause, 'SUMMARY_CLOUD_CONFIG_UNAVAILABLE')) return '还没有配置可用的模型，请先在「设置 → 模型与预算」完成配置。'
  if (isWorkspaceError(cause, 'SUMMARY_CLOUD_AUTH')) return '模型密钥或鉴权失败，请在「设置 → 模型与预算」检查配置。'
  if (isWorkspaceError(cause, 'SUMMARY_CLOUD_UNAVAILABLE')) return '无法连接到模型服务，请检查网络或接口地址后重试。'
  if (isWorkspaceError(cause, 'SUMMARY_CLOUD_REJECTED')) return '模型服务拒绝了本次请求，请检查模型名称与接口配置后重试。'
  if (isWorkspaceError(cause, 'SUMMARY_BUSY')) return '已有模型请求正在进行，请稍候再试。'
  if (isWorkspaceError(cause, 'SUMMARY_USAGE_UNAVAILABLE') || isWorkspaceError(cause, 'CLOUD_AUDIT_UNAVAILABLE')) {
    return '本地用量或审计记录暂不可用，请稍后重试。'
  }
  if (isWorkspaceError(cause, 'ANALYSIS_INVALID_RESPONSE')) return '模型返回的内容无法解析，请稍后重试。'
  if (isWorkspaceError(cause, 'ANALYSIS_SOURCES_CHANGED')) return '所选时间段内的日记刚刚有变化，请重新预览。'
  if (isWorkspaceError(cause, 'ANALYSIS_NO_ENTRIES')) return '这段时间没有可分析的日记。'
  if (isWorkspaceError(cause, 'SUMMARY_UNCERTAIN')) return '这次请求是否已扣费无法确认，请稍后刷新预算再重试。'
  if (isWorkspaceError(cause, 'BACKEND_UNAVAILABLE')) return '本地服务尚未就绪，请稍后重试。'
  if (isWorkspaceError(cause, 'REQUEST_FAILED')) return '请求本地服务失败，请稍后重试。'
  if (cause instanceof Error && cause.message.trim()) return cause.message
  if (typeof cause === 'string' && cause.trim()) return `操作失败（${cause.trim()}），请稍后重试。`
  return '操作失败，请稍后重试。'
}

async function load(): Promise<void> {
  if (!props.ready) return
  loading.value = true
  error.value = ''
  try {
    const result = await loadPeriodAnalyses()
    analyses.value = result.analyses
    settings.value = result.settings
    if (!selected.value && result.analyses.length > 0) selected.value = result.analyses[0]
  } catch (cause) {
    error.value = reason(cause)
  } finally {
    loading.value = false
  }
}

const latest = computed(() => analyses.value[0] ?? null)

function summaryLead(body: string): string {
  const firstParagraph = body.split(/\n\s*\n/)[0]?.trim() || body.trim()
  return firstParagraph.length > 140 ? `${firstParagraph.slice(0, 140)}…` : firstParagraph
}

function analysisSummary(item: PeriodAnalysis): string {
  let text = item.body.trim()
  if (item.themes.length || item.questions.length) {
    text = text
      .replace(/\n{2,}\*\*反复出现的主题\*\*[\s\S]*$/m, '')
      .replace(/\n{2,}\*\*值得继续想的问题\*\*[\s\S]*$/m, '')
      .trim()
  }
  return text || item.body.trim()
}

function openReview(): void {
  if (!props.dialogOnly) {
    emit('open-reports')
    return
  }
  if (dialog.value && !dialog.value.open) {
    dialog.value.showModal()
  }
  void load()
}

function close(): void {
  previewOpen.value = false
  cancelDelete()
  if (dialog.value?.open) {
    dialog.value.close()
  } else {
    emit('close')
  }
}

async function startPreview(): Promise<void> {
  if (!props.ready || previewing.value || analyzing.value) return
  if (range.value.start > range.value.end) {
    error.value = '开始日期不能晚于结束日期。'
    return
  }
  previewing.value = true
  error.value = ''
  message.value = ''
  try {
    preview.value = await previewPeriodAnalysis(range.value.start, range.value.end)
    previewOpen.value = true
  } catch (cause) {
    error.value = reason(cause)
  } finally {
    previewing.value = false
  }
}

async function confirmAnalyze(): Promise<void> {
  if (analyzing.value) return
  const targetStart = preview.value?.start ?? range.value.start
  const targetEnd = preview.value?.end ?? range.value.end
  analyzing.value = true
  error.value = ''
  message.value = ''
  try {
    const { analysis } = await generatePeriodAnalysis(targetStart, targetEnd)
    previewOpen.value = false
    message.value = '分析已保存到回顾。'
    selected.value = analysis
    await load()
    selected.value = analysis
  } catch (cause) {
    error.value = reason(cause)
  } finally {
    analyzing.value = false
  }
}

function requestRemoveAnalysis(item: PeriodAnalysis): void {
  if (deleting.value) return
  deleteTarget.value = item
  if (confirmDeleteDialog.value && !confirmDeleteDialog.value.open) {
    confirmDeleteDialog.value.showModal()
  }
}

function cancelDelete(): void {
  if (deleting.value) return
  if (confirmDeleteDialog.value?.open) {
    confirmDeleteDialog.value.close()
  }
  deleteTarget.value = null
}

async function confirmRemoveAnalysis(): Promise<void> {
  const item = deleteTarget.value
  if (!item || deleting.value) return
  deleting.value = true
  error.value = ''
  try {
    await deletePeriodAnalysis(item.id)
    if (confirmDeleteDialog.value?.open) {
      confirmDeleteDialog.value.close()
    }
    deleteTarget.value = null
    if (selected.value?.id === item.id) selected.value = null
    message.value = '已删除。'
    await load()
  } catch (cause) {
    if (confirmDeleteDialog.value?.open) {
      confirmDeleteDialog.value.close()
    }
    deleteTarget.value = null
    error.value = reason(cause)
  } finally {
    deleting.value = false
  }
}

async function toggleAuto(): Promise<void> {
  if (savingAuto.value) return
  savingAuto.value = true
  error.value = ''
  try {
    const { settings: saved } = await saveAnalysisSettings(!autoOn.value)
    settings.value = saved
    message.value = saved.auto ? '已开启每周自动分析。' : '已关闭自动分析。'
  } catch (cause) {
    error.value = reason(cause)
  } finally {
    savingAuto.value = false
  }
}

function openSource(source: { entry_id: string }): void {
  const entry = props.entries.find(item => item.id === source.entry_id)
  if (!entry) return
  close()
  emit('open-entry', entry)
}

watch([preset, customStart, customEnd], () => {
  previewOpen.value = false
  preview.value = null
})

onMounted(() => {
  if (!props.dialogOnly) {
    void load()
  }
})
defineExpose({ openReview, refresh: load })
</script>

<template>
  <section v-if="!dialogOnly" class="analysis-summary-card" aria-label="每周回顾摘要">
    <p v-if="loading" class="analysis-summary-card__status" role="status">正在读取最近回顾…</p>
    <p v-else-if="error" class="analysis-summary-card__error" role="alert">{{ error }}</p>
    <template v-else-if="latest">
      <div class="analysis-summary-card__meta">
        <span>{{ latest.start }} 至 {{ latest.end }}</span>
        <span>{{ latest.automatic ? '自动周回顾' : '手动回顾' }} · {{ latest.sources.length }} 篇</span>
      </div>
      <p class="analysis-summary-card__body">{{ summaryLead(latest.body) }}</p>
      <div v-if="latest.themes.length" class="analysis-summary-card__themes">
        <span v-for="theme in latest.themes.slice(0, 4)" :key="theme"># {{ theme }}</span>
      </div>
      <div class="analysis-summary-card__actions">
        <button type="button" class="button" @click="emit('open-revisit')">去回望查看</button>
        <button type="button" class="button" @click="emit('open-reports')">管理与生成</button>
      </div>
    </template>
    <template v-else>
      <p class="analysis-summary-card__empty">
        每隔一周自动汇总普通日记并保存在回望中，私密日记不会发送。
      </p>
      <div class="analysis-summary-card__actions">
        <button type="button" class="button button--primary" @click="emit('open-reports')">生成第一份周回顾</button>
      </div>
    </template>
  </section>

  <Teleport v-else to="body">
    <dialog
      ref="dialog"
      class="analysis-dialog"
      aria-labelledby="analysis-dialog-title"
      @cancel.prevent="close"
      @close="emit('close')"
      @click.self="close"
    >
      <section class="analysis-page analysis-page--dialog">
        <header class="analysis-page__head">
          <div class="analysis-page__title">
            <p class="eyebrow">日记回顾</p>
            <h2 id="analysis-dialog-title">每周回顾</h2>
            <p class="muted">
              每隔一周自动汇总普通日记，也可手动选择时段生成回顾。私密日记不会发出。
            </p>
          </div>
          <div class="analysis-head-actions">
            <label class="analysis-auto">
              <input type="checkbox" :checked="autoOn" :disabled="savingAuto" @change="toggleAuto" />
              <span>每周自动回顾</span>
            </label>
            <button type="button" class="ghost-button" @click="close">关闭</button>
          </div>
        </header>

        <div class="analysis-toolbar">
          <section class="analysis-controls" aria-label="回顾时段">
            <div class="analysis-range" role="group" aria-label="快捷时段">
              <button type="button" class="chip" :class="{ active: preset === 'week' }" @click="preset = 'week'">最近一周</button>
              <button type="button" class="chip" :class="{ active: preset === 'month' }" @click="preset = 'month'">本月</button>
              <button type="button" class="chip" :class="{ active: preset === 'custom' }" @click="preset = 'custom'">自定义</button>
            </div>
            <div v-if="preset === 'custom'" class="analysis-dates">
              <input v-model="customStart" type="date" aria-label="开始日期" />
              <span class="analysis-dates__sep">至</span>
              <input v-model="customEnd" type="date" aria-label="结束日期" />
            </div>
            <button type="button" class="button" :disabled="!ready || previewing || analyzing" @click="startPreview">
              {{ previewing ? '正在预览…' : '分析这段时间' }}
            </button>
          </section>

          <p v-if="message" class="form-message" role="status">{{ message }}</p>
          <p v-if="error" class="form-error" role="alert">{{ error }}</p>

          <div v-if="previewOpen && preview" class="analysis-preview-bar">
            <p class="analysis-preview-bar__text">
              将发送 <strong>{{ preview.entry_count }}</strong> 篇日记（约 {{ preview.characters }} 字）。
              <template v-if="preview.private_count">另有 {{ preview.private_count }} 篇私密日记不会发送。</template>
              <template v-if="preview.entry_count === 0">这段时间没有可分析的普通日记。</template>
              <template v-else-if="!preview.configured">尚未配置模型，请先在「设置 → 模型与预算」完成配置。</template>
            </p>
            <div class="analysis-actions">
              <button type="button" class="ghost-button" :disabled="analyzing" @click="previewOpen = false">取消</button>
              <button
                type="button"
                class="button button--primary"
                :disabled="!preview.configured || preview.entry_count === 0 || analyzing"
                @click="confirmAnalyze"
              >
                {{ analyzing ? '正在分析…' : '确认发送并分析' }}
              </button>
            </div>
          </div>
        </div>

        <div class="analysis-columns">
          <aside class="analysis-list" aria-label="历史回顾">
            <p class="analysis-list__heading">历史回顾<span v-if="analyses.length"> · {{ analyses.length }}</span></p>
            <p v-if="loading" class="muted analysis-list__empty">正在读取…</p>
            <p v-else-if="analyses.length === 0" class="muted analysis-list__empty">还没有分析记录。选一段时间开始第一次分析。</p>
            <div v-else class="analysis-list__items">
              <button
                v-for="item in analyses"
                :key="item.id"
                type="button"
                class="analysis-item"
                :class="{ active: selected?.id === item.id }"
                @click="selected = item"
              >
                <span class="analysis-item__title">{{ item.title }}</span>
                <span class="analysis-item__meta">
                  <span>{{ formatCreated(item.created_at) }}</span>
                  <span v-if="item.automatic" class="analysis-item__badge">自动</span>
                </span>
              </button>
            </div>
          </aside>

          <article v-if="selected" class="analysis-detail" aria-live="polite">
            <header class="analysis-detail__head">
              <div>
                <h3>{{ selected.title }}</h3>
                <p class="analysis-detail__meta">
                  生成于 {{ formatCreated(selected.created_at) }} · {{ selected.model }}
                  <template v-if="selected.sources.length"> · 引用 {{ selected.sources.length }} 篇</template>
                </p>
              </div>
              <button type="button" class="ghost-button ghost-button--danger" :disabled="deleting" @click="requestRemoveAnalysis(selected)">删除</button>
            </header>

            <div class="analysis-body">{{ analysisSummary(selected) }}</div>

            <section v-if="selected.themes.length" class="analysis-section">
              <h4>反复出现的主题</h4>
              <div class="analysis-themes">
                <span v-for="theme in selected.themes" :key="theme" class="analysis-theme-pill">{{ theme }}</span>
              </div>
            </section>

            <section v-if="selected.questions.length" class="analysis-section">
              <h4>值得继续想的问题</h4>
              <ul class="analysis-questions">
                <li v-for="question in selected.questions" :key="question">{{ question }}</li>
              </ul>
            </section>

            <section v-if="selected.sources.length" class="analysis-section">
              <h4>引用的日记</h4>
              <div class="analysis-sources">
                <button
                  v-for="source in selected.sources"
                  :key="source.entry_id"
                  type="button"
                  class="analysis-source"
                  @click="openSource(source)"
                >
                  <span class="analysis-source__date">{{ formatDay(source.date) }}</span>
                  <span class="analysis-source__title">{{ source.title || '无题' }}</span>
                </button>
              </div>
            </section>
          </article>
          <article v-else class="analysis-detail analysis-detail--empty">
            <p class="muted">选择左侧一条回顾查看内容。</p>
          </article>
        </div>
      </section>

      <dialog
        ref="confirmDeleteDialog"
        class="analysis-confirm-dialog"
        aria-labelledby="analysis-delete-title"
        @cancel.prevent="cancelDelete"
        @click.self="cancelDelete"
      >
        <div class="analysis-confirm">
          <h3 id="analysis-delete-title">删除这条回顾？</h3>
          <p v-if="deleteTarget" class="analysis-confirm__body">
            将永久删除「{{ deleteTarget.title }}」，此操作不可撤销。
          </p>
          <div class="analysis-confirm__actions">
            <button type="button" class="ghost-button" :disabled="deleting" @click="cancelDelete">取消</button>
            <button type="button" class="analysis-confirm__danger" :disabled="deleting" @click="confirmRemoveAnalysis">
              {{ deleting ? '正在删除…' : '确认删除' }}
            </button>
          </div>
        </div>
      </dialog>
    </dialog>
  </Teleport>
</template>

<style scoped>
.analysis-summary-card {
  display: grid;
  gap: 10px;
}
.analysis-summary-card__meta {
  display: flex;
  flex-wrap: wrap;
  justify-content: space-between;
  gap: 6px;
  color: var(--warm, var(--muted));
  font-size: 11px;
}
.analysis-summary-card__body,
.analysis-summary-card__empty {
  margin: 0;
  color: var(--text);
  font-size: 13px;
  line-height: 1.7;
}
.analysis-summary-card__empty,
.analysis-summary-card__status {
  color: var(--muted);
  font-size: 12px;
}
.analysis-summary-card__error {
  margin: 0;
  color: var(--error);
  font-size: 12px;
}
.analysis-summary-card__themes {
  display: flex;
  flex-wrap: wrap;
  gap: 6px;
}
.analysis-summary-card__themes span {
  padding: 2px 8px;
  border-radius: 999px;
  background: color-mix(in srgb, var(--paper) 75%, transparent);
  color: var(--muted);
  font-size: 11px;
}
.analysis-summary-card__actions {
  display: flex;
  flex-wrap: wrap;
  gap: 8px;
  margin-top: 2px;
}
.analysis-page {
  display: flex;
  flex-direction: column;
  gap: 16px;
  min-height: 0;
  background: var(--paper, var(--surface));
}
.analysis-page--dialog {
  padding: 24px 28px 22px;
  height: min(84vh, 760px);
  overflow: hidden;
}
.analysis-head-actions {
  display: flex;
  align-items: center;
  gap: 10px;
  flex-wrap: wrap;
  flex: none;
}
.analysis-page__head {
  display: flex;
  align-items: flex-start;
  justify-content: space-between;
  gap: 20px;
  flex: none;
}
.analysis-page__title .eyebrow {
  margin: 0;
  font-size: 11px;
  letter-spacing: 0.08em;
  color: var(--warm, var(--muted));
}
.analysis-page__head h2 {
  margin: 3px 0 4px;
  font-family: var(--serif);
  font-size: 22px;
  font-weight: 650;
  letter-spacing: 0.02em;
}
.analysis-page__title .muted {
  margin: 0;
  font-size: 12.5px;
  color: var(--muted);
  line-height: 1.5;
}
.analysis-auto {
  display: inline-flex;
  align-items: center;
  gap: 7px;
  padding: 5px 11px;
  border: 1px solid var(--line, var(--border));
  border-radius: 999px;
  background: var(--panel, var(--surface));
  white-space: nowrap;
  font-size: 12px;
  color: var(--muted);
  cursor: pointer;
}
.analysis-auto input {
  accent-color: var(--accent);
}
.analysis-toolbar {
  display: grid;
  gap: 10px;
  flex: none;
  padding-bottom: 14px;
  border-bottom: 1px solid var(--line, var(--border));
}
.analysis-controls {
  display: flex;
  align-items: center;
  gap: 10px;
  flex-wrap: wrap;
}
.analysis-range {
  display: inline-flex;
  gap: 3px;
  padding: 3px;
  border: 1px solid var(--line, var(--border));
  border-radius: 999px;
  background: var(--panel, var(--surface));
}
.analysis-dates {
  display: flex;
  align-items: center;
  gap: 6px;
}
.analysis-dates__sep {
  color: var(--muted);
  font-size: 12px;
}
.analysis-dates input {
  padding: 5px 9px;
  border: 1px solid var(--line, var(--border));
  border-radius: 8px;
  background: var(--paper, var(--surface));
  font-size: 12.5px;
}
.chip {
  padding: 5px 13px;
  border: 1px solid transparent;
  border-radius: 999px;
  background: transparent;
  color: var(--muted);
  font-size: 12.5px;
  cursor: pointer;
  transition: background-color 140ms ease, color 140ms ease, border-color 140ms ease;
}
.chip:hover:not(.active) {
  color: var(--text);
}
.chip.active {
  border-color: color-mix(in srgb, var(--accent) 28%, var(--line, var(--border)));
  background: var(--active);
  color: var(--accent);
  font-weight: 600;
}
.analysis-preview-bar {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 14px;
  flex-wrap: wrap;
  padding: 11px 14px;
  border: 1px solid color-mix(in srgb, var(--accent) 24%, var(--line, var(--border)));
  border-radius: 11px;
  background: color-mix(in srgb, var(--accent) 5%, var(--panel, var(--surface)));
}
.analysis-preview-bar__text {
  margin: 0;
  font-size: 13px;
  line-height: 1.55;
  color: var(--text);
}
.analysis-actions {
  display: flex;
  align-items: center;
  gap: 8px;
  flex: none;
}
.form-message,
.form-error {
  margin: 0;
  padding: 9px 13px;
  border-radius: 9px;
  font-size: 12.5px;
  line-height: 1.5;
}
.form-message {
  border: 1px solid color-mix(in srgb, var(--accent) 32%, var(--border));
  background: color-mix(in srgb, var(--accent) 8%, var(--panel));
  color: var(--text);
}
.form-error {
  border: 1px solid color-mix(in srgb, var(--error, #b42318) 38%, var(--border));
  background: color-mix(in srgb, var(--error, #b42318) 8%, var(--panel));
  color: var(--error, #b42318);
}
.ghost-button {
  padding: 6px 12px;
  border: 1px solid var(--line, var(--border));
  border-radius: 8px;
  background: transparent;
  color: var(--muted);
  font-size: 12.5px;
  cursor: pointer;
  transition: color 140ms ease, border-color 140ms ease, background-color 140ms ease;
}
.ghost-button:hover:not(:disabled) {
  color: var(--text);
  background: var(--active);
  border-color: color-mix(in srgb, var(--text) 20%, var(--line, var(--border)));
}
.ghost-button--danger:hover:not(:disabled) {
  color: var(--error, #b42318);
  border-color: color-mix(in srgb, var(--error, #b42318) 36%, var(--line, var(--border)));
  background: color-mix(in srgb, var(--error, #b42318) 7%, transparent);
}
.analysis-columns {
  display: grid;
  grid-template-columns: minmax(205px, 240px) minmax(0, 1fr);
  gap: 18px;
  flex: 1;
  min-height: 0;
  overflow: hidden;
}
.analysis-list {
  display: flex;
  flex-direction: column;
  gap: 8px;
  min-height: 0;
  overflow: hidden;
}
.analysis-list__heading {
  margin: 0;
  padding: 0 4px;
  font-size: 11.5px;
  font-weight: 600;
  color: var(--muted);
  letter-spacing: 0.04em;
  flex: none;
}
.analysis-list__empty {
  margin: 4px;
  font-size: 12.5px;
  line-height: 1.6;
}
.analysis-list__items {
  display: grid;
  gap: 6px;
  align-content: start;
  overflow: auto;
  padding-right: 2px;
}
.analysis-item {
  display: grid;
  gap: 4px;
  padding: 10px 12px;
  border: 1px solid transparent;
  border-radius: 10px;
  background: color-mix(in srgb, var(--panel, var(--surface)) 75%, transparent);
  text-align: left;
  cursor: pointer;
  transition: background-color 140ms ease, border-color 140ms ease;
}
.analysis-item:hover:not(.active) {
  background: var(--panel, var(--surface));
  border-color: var(--line, var(--border));
}
.analysis-item.active {
  border-color: color-mix(in srgb, var(--accent) 42%, var(--line, var(--border)));
  background: var(--active);
}
.analysis-item__title {
  font-size: 13px;
  font-weight: 600;
  color: var(--text);
}
.analysis-item__meta {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 6px;
  font-size: 11.5px;
  color: var(--muted);
}
.analysis-item__badge {
  padding: 1px 6px;
  border-radius: 999px;
  background: color-mix(in srgb, var(--accent) 12%, transparent);
  color: var(--accent);
  font-size: 10.5px;
  font-weight: 600;
}
.analysis-detail {
  display: flex;
  flex-direction: column;
  gap: 20px;
  padding: 22px 24px;
  border: 1px solid var(--line, var(--border));
  border-radius: 12px;
  background: var(--panel, var(--surface));
  min-width: 0;
  min-height: 0;
  overflow: auto;
}
.analysis-detail__head {
  display: flex;
  justify-content: space-between;
  align-items: flex-start;
  gap: 16px;
  padding-bottom: 14px;
  border-bottom: 1px solid color-mix(in srgb, var(--line, var(--border)) 75%, transparent);
}
.analysis-detail__head h3 {
  margin: 0 0 5px;
  font-family: var(--serif);
  font-size: 19px;
  font-weight: 650;
}
.analysis-detail__meta {
  margin: 0;
  font-size: 12px;
  color: var(--muted);
}
.analysis-body {
  font-size: 14.5px;
  line-height: 1.85;
  color: var(--text);
  white-space: pre-wrap;
}
.analysis-section {
  display: grid;
  gap: 10px;
  padding-top: 14px;
  border-top: 1px solid color-mix(in srgb, var(--line, var(--border)) 65%, transparent);
}
.analysis-section h4 {
  margin: 0;
  font-size: 12.5px;
  font-weight: 650;
  color: var(--warm, var(--muted));
  letter-spacing: 0.03em;
}
.analysis-themes {
  display: flex;
  flex-wrap: wrap;
  gap: 7px;
}
.analysis-theme-pill {
  padding: 4px 11px;
  border: 1px solid color-mix(in srgb, var(--accent) 22%, var(--line, var(--border)));
  border-radius: 999px;
  background: color-mix(in srgb, var(--accent) 6%, var(--paper, var(--surface)));
  color: var(--text);
  font-size: 12.5px;
  line-height: 1.4;
}
.analysis-questions {
  margin: 0;
  padding-left: 18px;
  display: grid;
  gap: 7px;
  font-size: 13.5px;
  line-height: 1.65;
  color: var(--text);
}
.analysis-questions li::marker {
  color: var(--accent);
}
.analysis-sources {
  display: grid;
  gap: 6px;
}
.analysis-source {
  display: flex;
  align-items: baseline;
  gap: 10px;
  padding: 7px 10px;
  border: 1px solid color-mix(in srgb, var(--line, var(--border)) 85%, transparent);
  border-radius: 8px;
  background: var(--paper, var(--surface));
  text-align: left;
  font-size: 13px;
  cursor: pointer;
  transition: border-color 140ms ease, background-color 140ms ease;
}
.analysis-source:hover {
  border-color: color-mix(in srgb, var(--accent) 36%, var(--line, var(--border)));
  background: var(--active);
}
.analysis-source__date {
  flex: none;
  font-size: 12px;
  color: var(--muted);
  font-variant-numeric: tabular-nums;
}
.analysis-source__title {
  color: var(--text);
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}
.analysis-detail--empty {
  align-items: center;
  justify-content: center;
}
.analysis-dialog {
  border: 1px solid var(--line, var(--border));
  padding: 0;
  border-radius: 16px;
  width: min(1020px, 92vw);
  max-height: 86vh;
  overflow: hidden;
  background: var(--paper, var(--surface));
  color: var(--text);
  box-shadow: 0 24px 64px rgb(0 0 0 / 0.24);
}
.analysis-dialog::backdrop {
  background: rgb(20 18 15 / 0.42);
  backdrop-filter: blur(2px);
}
.analysis-confirm-dialog {
  border: 1px solid var(--line, var(--border));
  padding: 0;
  border-radius: 14px;
  width: min(380px, 90vw);
  background: var(--paper, var(--surface));
  color: var(--text);
  box-shadow: 0 20px 52px rgb(0 0 0 / 0.28);
}
.analysis-confirm-dialog::backdrop {
  background: rgb(20 18 15 / 0.36);
}
.analysis-confirm {
  display: grid;
  gap: 12px;
  padding: 20px 22px 18px;
}
.analysis-confirm h3 {
  margin: 0;
  font-family: var(--serif);
  font-size: 17px;
  font-weight: 650;
}
.analysis-confirm__body {
  margin: 0;
  font-size: 13px;
  line-height: 1.6;
  color: var(--muted);
}
.analysis-confirm__actions {
  display: flex;
  justify-content: flex-end;
  gap: 8px;
  margin-top: 4px;
}
.analysis-confirm__danger {
  padding: 6px 14px;
  border: 1px solid color-mix(in srgb, var(--error, #b42318) 45%, transparent);
  border-radius: 8px;
  background: var(--error, #b42318);
  color: #fff;
  font-size: 12.5px;
  font-weight: 600;
  cursor: pointer;
  transition: opacity 140ms ease;
}
.analysis-confirm__danger:hover:not(:disabled) {
  opacity: 0.9;
}
@media (max-width: 760px) {
  .analysis-columns {
    grid-template-columns: 1fr;
    overflow: auto;
  }
  .analysis-list {
    max-height: 180px;
  }
}
</style>