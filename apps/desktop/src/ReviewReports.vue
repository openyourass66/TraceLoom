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

const USD_MICRO_UNIT = 1_000_000

const dialog = ref<HTMLDialogElement | null>(null)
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

function formatUsd(value: number): string {
  return new Intl.NumberFormat('zh-CN', {
    style: 'currency',
    currency: 'CNY',
    currencyDisplay: 'narrowSymbol',
    minimumFractionDigits: 2,
    maximumFractionDigits: 2,
  }).format(value / USD_MICRO_UNIT)
}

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

async function removeAnalysis(item: PeriodAnalysis): Promise<void> {
  if (!window.confirm(`删除「${item.title}」这条回顾？`)) return
  try {
    await deletePeriodAnalysis(item.id)
    if (selected.value?.id === item.id) selected.value = null
    message.value = '已删除。'
    await load()
  } catch (cause) {
    error.value = reason(cause)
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
          <div>
            <p class="eyebrow">日记回顾</p>
            <h2 id="analysis-dialog-title">每周回顾</h2>
            <p class="muted">
              每隔一周自动汇总普通日记，也可手动选择时段生成回顾。私密日记不会发出。
            </p>
          </div>
          <div class="analysis-head-actions">
            <label class="analysis-auto">
              <input type="checkbox" :checked="autoOn" :disabled="savingAuto" @change="toggleAuto" />
              <span>每周自动回顾一次</span>
            </label>
            <button type="button" class="button" @click="close">关闭</button>
          </div>
        </header>

    <p v-if="message" class="form-message" role="status">{{ message }}</p>
    <p v-if="error" class="form-error" role="alert">{{ error }}</p>

    <section class="analysis-controls">
      <div class="analysis-range">
        <button type="button" class="chip" :class="{ active: preset === 'week' }" @click="preset = 'week'">最近一周</button>
        <button type="button" class="chip" :class="{ active: preset === 'month' }" @click="preset = 'month'">本月</button>
        <button type="button" class="chip" :class="{ active: preset === 'custom' }" @click="preset = 'custom'">自定义</button>
      </div>
      <div v-if="preset === 'custom'" class="analysis-dates">
        <input v-model="customStart" type="date" aria-label="开始日期" />
        <span>至</span>
        <input v-model="customEnd" type="date" aria-label="结束日期" />
      </div>
      <button type="button" class="button" :disabled="!ready || previewing || analyzing" @click="startPreview">
        {{ previewing ? '正在预览…' : '分析这段时间' }}
      </button>
    </section>

    <p v-if="previewOpen && preview" class="analysis-preview">
      将发送 {{ preview.entry_count }} 篇日记（约 {{ preview.characters }} 字），
      预计费用 {{ formatUsd(preview.estimated_microusd) }}。
      <template v-if="preview.private_count">另有 {{ preview.private_count }} 篇私密日记不会发送。</template>
      <template v-if="preview.entry_count === 0">这段时间没有可分析的普通日记。</template>
      <template v-else-if="!preview.configured">尚未配置模型，请先在「设置 → 模型与预算」完成配置。</template>
    </p>
    <div v-if="previewOpen && preview" class="analysis-actions">
      <button
        type="button"
        class="button button--primary"
        :disabled="!preview.configured || preview.entry_count === 0 || analyzing"
        @click="confirmAnalyze"
      >
        {{ analyzing ? '正在分析…' : '确认发送并分析' }}
      </button>
      <button type="button" class="ghost-button" :disabled="analyzing" @click="previewOpen = false">取消</button>
    </div>

    <div class="analysis-columns">
      <aside class="analysis-list" aria-label="历史回顾">
        <p v-if="loading" class="muted">正在读取…</p>
        <p v-else-if="analyses.length === 0" class="muted">还没有分析记录。选一段时间开始第一次分析。</p>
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
            {{ formatCreated(item.created_at) }}<template v-if="item.automatic"> · 自动</template>
          </span>
        </button>
      </aside>

      <article v-if="selected" class="analysis-detail" aria-live="polite">
        <header class="analysis-detail__head">
          <div>
            <h3>{{ selected.title }}</h3>
            <p class="muted">生成于 {{ formatCreated(selected.created_at) }} · {{ selected.model }}</p>
          </div>
          <button type="button" class="ghost-button" @click="removeAnalysis(selected)">删除</button>
        </header>

        <div class="analysis-body">{{ selected.body }}</div>

        <section v-if="selected.sources.length" class="analysis-sources">
          <h4>引用的日记</h4>
          <button
            v-for="source in selected.sources"
            :key="source.entry_id"
            type="button"
            class="analysis-source"
            @click="openSource(source)"
          >
            <span>{{ formatDay(source.date) }}</span>
            <span>{{ source.title || '无题' }}</span>
          </button>
        </section>
      </article>
      <article v-else class="analysis-detail analysis-detail--empty">
        <p class="muted">选择左侧一条回顾查看内容。</p>
      </article>
    </div>
      </section>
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
  display: grid;
  gap: 16px;
  padding: 20px;
  min-height: 100%;
  overflow: auto;
  background: var(--paper, var(--surface));
}
.analysis-page--dialog {
  padding: 24px 28px;
  max-height: 88vh;
}
.analysis-head-actions {
  display: flex;
  align-items: center;
  gap: 12px;
  flex-wrap: wrap;
}
.analysis-page__head {
  display: flex;
  align-items: flex-start;
  justify-content: space-between;
  gap: 24px;
}
.analysis-page__head h2 {
  margin: 4px 0 6px;
  font-size: 22px;
}
.analysis-auto {
  display: flex;
  align-items: center;
  gap: 8px;
  white-space: nowrap;
  font-size: 13px;
}
.analysis-controls {
  display: flex;
  align-items: center;
  gap: 12px;
  flex-wrap: wrap;
}
.analysis-range {
  display: flex;
  gap: 6px;
}
.analysis-dates {
  display: flex;
  align-items: center;
  gap: 6px;
}
.analysis-dates input {
  padding: 6px 8px;
  border: 1px solid var(--border);
  border-radius: 6px;
}
.chip {
  padding: 6px 12px;
  border: 1px solid var(--border);
  border-radius: 999px;
  background: transparent;
  cursor: pointer;
}
.chip.active {
  border-color: var(--accent);
  color: var(--accent);
}
.analysis-preview {
  padding: 10px 14px;
  border: 1px solid var(--border);
  border-radius: 8px;
  background: var(--panel);
}
.analysis-actions {
  display: flex;
  align-items: center;
  gap: 8px;
}
.form-message,
.form-error {
  margin: 0;
  padding: 10px 14px;
  border-radius: 8px;
  font-size: 13px;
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
  padding: 7px 14px;
  border: 1px solid var(--border);
  border-radius: 8px;
  background: transparent;
  color: var(--muted);
  font-size: 13px;
  cursor: pointer;
}
.ghost-button:hover:not(:disabled) {
  color: var(--text);
  border-color: color-mix(in srgb, var(--text) 25%, var(--border));
}
.analysis-columns {
  display: grid;
  grid-template-columns: minmax(220px, 280px) minmax(0, 1fr);
  gap: 16px;
  align-items: start;
}
.analysis-list {
  display: grid;
  gap: 6px;
  align-content: start;
}
.analysis-item {
  display: grid;
  gap: 4px;
  padding: 10px 12px;
  border: 1px solid transparent;
  border-radius: 8px;
  background: var(--panel);
  text-align: left;
  cursor: pointer;
}
.analysis-item.active {
  border-color: var(--accent);
}
.analysis-item__title {
  font-weight: 600;
}
.analysis-item__meta {
  font-size: 12px;
  color: var(--muted);
}
.analysis-detail {
  display: grid;
  gap: 16px;
  padding: 18px;
  border: 1px solid var(--border);
  border-radius: 10px;
  background: var(--panel);
  min-width: 0;
}
.analysis-detail__head {
  display: flex;
  justify-content: space-between;
  align-items: flex-start;
  gap: 16px;
}
.analysis-body {
  white-space: pre-wrap;
  line-height: 1.75;
}
.analysis-sources {
  display: grid;
  gap: 6px;
}
.analysis-source {
  display: flex;
  gap: 10px;
  padding: 6px 8px;
  border: 1px solid var(--border);
  border-radius: 6px;
  background: transparent;
  text-align: left;
  cursor: pointer;
}
.analysis-detail--empty {
  place-content: center;
}
.analysis-dialog {
  border: 1px solid var(--line, var(--border));
  padding: 0;
  border-radius: 12px;
  width: min(1040px, 94vw);
  max-height: 88vh;
  overflow: hidden;
  background: var(--paper, var(--surface));
  color: var(--text);
  box-shadow: 0 20px 60px rgb(0 0 0 / 0.25);
}
.analysis-dialog::backdrop {
  background: rgb(0 0 0 / 0.45);
}
</style>