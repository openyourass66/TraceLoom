<script setup lang="ts">
import { useWorkspacePage } from './workspacePage'
import { computed, onBeforeUnmount, ref, watch } from 'vue'
import {
  generateReportInsights,
  isWorkspaceError,
  previewReportInsights,
  reviewReports,
  reviewSchedule,
  type ReviewPeriod,
  type EntrySummary,
  type ReportInsightLine,
  type ReportInsightPreview,
  type ReportInsightResult,
  type ReportInsightSource,
  type ReviewReport,
  type ReviewReportAction,
  type ReviewReportComparison,
  type ReviewReportItem,
} from './workspace'

const props = defineProps<{ entries: EntrySummary[]; ready: boolean; dialogOnly?: boolean }>()
const emit = defineEmits<{ openEntry: [EntrySummary]; close: [] }>()

const MAX_ITEMS = 100
const WEEK_MS = 7 * 24 * 60 * 60 * 1000

interface DateRange {
  from: string
  to: string
}

interface AppliedReview extends DateRange {
  q: string
}

interface TrendMonth {
  month: string
  count: number
  width: string
}

const showPage = useWorkspacePage('reports')
const dialog = ref<HTMLDialogElement | null>(null)
const homeReport = ref<ReviewReport | null>(null)
const homeLoading = ref(false)
const homeBusy = ref(false)
const homeError = ref('')
const homeRange = ref(weekRange(0))
const pendingPeriods = ref<ReviewPeriod[]>([])
const scheduleFailed = ref(false)
const scheduleError = ref(false)
let scheduleRequest = 0
let homeRequest = 0

const preset = ref<'week' | 'month' | 'year' | 'custom'>('week')
const weekOffset = ref(0)
const monthOffset = ref(0)
const yearOffset = ref(0)
const topicDraft = ref('')
const customFrom = ref('')
const customTo = ref('')
const applied = ref<AppliedReview | null>(null)
const report = ref<ReviewReport | null>(null)
const loading = ref(false)
const deciding = ref(false)
const error = ref('')
const rangeError = ref('')
let requestTicket = 0

const insightBusy = ref(false)
const insightError = ref('')
const insightPreview = ref<ReportInsightPreview | null>(null)
const insightResult = ref<ReportInsightResult | null>(null)

const busy = computed(() => loading.value || deciding.value)
const insightGroups = computed(() => {
  const result = insightResult.value
  if (!result) return [] as { key: string; title: string; lines: ReportInsightLine[] }[]
  return [
    { key: 'insights', title: '洞察', lines: result.insights },
    { key: 'changes', title: '变化', lines: result.changes },
    { key: 'open_loops', title: '未完成', lines: result.open_loops },
  ].filter((group): group is { key: string; title: string; lines: ReportInsightLine[] } => (
    group.lines.length > 0
  ))
})
const insightMeta = computed(() => {
  const preview = insightPreview.value
  if (!preview) return ''
  const parts = [
    `模型 ${preview.model}`,
    `本次发送 ${preview.sources.length} 条摘要`,
    `预估 ${preview.estimated_points} 点`,
  ]
  if (preview.usage) parts.push(`本月剩余 ${preview.usage.available} 点`)
  return parts.join(' · ')
})
const insightBlocked = computed(() => {
  const preview = insightPreview.value
  if (!preview || preview.preview_id) return ''
  if (!preview.configured) return '尚未为「回顾洞察」配置模型，可在模型设置中指定。'
  if (!preview.sources.length) return '本期没有可发送的已整理摘要。'
  if (!preview.usage) return '云端用量账本不可读，暂时无法生成。'
  return '暂时无法生成洞察预览。'
})
const entryMap = computed(() => new Map<string, EntrySummary>(
  props.entries.map((entry): [string, EntrySummary] => [entry.id, entry]),
))
const appliedLabel = computed(() => (applied.value ? rangeLabel(applied.value.from, applied.value.to) : ''))
const appliedDateRange = computed(() => (applied.value ? `${applied.value.from} 至 ${applied.value.to}` : ''))
const weekOffsetText = computed(() => weekLabel(weekOffset.value))
const monthOffsetText = computed(() => monthLabel(monthOffset.value))
const yearOffsetText = computed(() => yearLabel(yearOffset.value))
const statusLabels = { new: '未标记', saved: '已保存', ignored: '已忽略' } as const
const annualScope = computed(() => isYearRange(applied.value))
const goalClues = computed(() => {
  const goals = report.value?.goals
  if (!Array.isArray(goals)) return []
  return goals.filter(goal => Boolean(goal?.origin))
})
const comparisonTrends = computed<TrendMonth[][]>(() =>
  (report.value?.comparisons ?? []).map(comparison => monthTrend(comparison)),
)
const annualClues = computed<ReviewReportComparison[]>(() => {
  if (!annualScope.value) return []
  return (report.value?.comparisons ?? []).filter(
    comparison => (comparison.months?.length ?? 0) > 1,
  )
})

function pad2(value: number): string {
  return String(value).padStart(2, '0')
}

function formatDay(date: Date): string {
  return `${date.getFullYear()}-${pad2(date.getMonth() + 1)}-${pad2(date.getDate())}`
}

function parseDay(value: string): Date | null {
  const match = /^(\d{4})-(\d{2})-(\d{2})$/.exec(value)
  if (!match) return null
  const year = Number(match[1])
  const month = Number(match[2])
  const day = Number(match[3])
  const date = new Date(year, month - 1, day)
  if (date.getFullYear() !== year || date.getMonth() !== month - 1 || date.getDate() !== day) {
    return null
  }
  return date
}

function today(): Date {
  const now = new Date()
  return new Date(now.getFullYear(), now.getMonth(), now.getDate())
}

function mondayOf(date: Date): Date {
  const copy = new Date(date.getFullYear(), date.getMonth(), date.getDate())
  copy.setDate(copy.getDate() - ((copy.getDay() + 6) % 7))
  return copy
}

function addDays(date: Date, days: number): Date {
  const copy = new Date(date.getFullYear(), date.getMonth(), date.getDate())
  copy.setDate(copy.getDate() + days)
  return copy
}

function weekRange(offset: number): DateRange {
  const monday = addDays(mondayOf(today()), offset * 7)
  return { from: formatDay(monday), to: formatDay(addDays(monday, 6)) }
}

function monthRange(offset: number): DateRange {
  const now = today()
  const first = new Date(now.getFullYear(), now.getMonth() + offset, 1)
  const last = new Date(now.getFullYear(), now.getMonth() + offset + 1, 0)
  return { from: formatDay(first), to: formatDay(last) }
}

function yearRange(offset = 0): DateRange {
  const year = today().getFullYear() + offset
  return { from: `${year}-01-01`, to: `${year}-12-31` }
}

function weekLabel(offset: number): string {
  if (offset === 0) return '本周'
  if (offset === -1) return '上周'
  if (offset === 1) return '下周'
  return offset < 0 ? `${-offset} 周前` : `${offset} 周后`
}

function monthLabel(offset: number): string {
  if (offset === 0) return '本月'
  if (offset === -1) return '上月'
  if (offset === 1) return '下月'
  return offset < 0 ? `${-offset} 个月前` : `${offset} 个月后`
}

function yearLabel(offset: number): string {
  if (offset === 0) return '今年'
  if (offset === -1) return '去年'
  if (offset === 1) return '明年'
  return offset < 0 ? `${-offset} 年前` : `${offset} 年后`
}

function isYearRange(range: DateRange | null): boolean {
  if (!range) return false
  const first = parseDay(range.from)
  const last = parseDay(range.to)
  return Boolean(
    first && last
    && first.getMonth() === 0 && first.getDate() === 1
    && last.getMonth() === 11 && last.getDate() === 31
    && first.getFullYear() === last.getFullYear(),
  )
}

function rangeLabel(from: string, to: string): string {
  const range = { from, to }
  if (isYearRange(range)) {
    return yearLabel(parseDay(from)!.getFullYear() - today().getFullYear())
  }
  const weekStart = parseDay(from)
  if (weekStart && formatDay(addDays(weekStart, 6)) === to) {
    const difference = Math.round((weekStart.getTime() - mondayOf(today()).getTime()) / WEEK_MS)
    return weekLabel(difference)
  }
  const first = parseDay(from)
  if (first && first.getDate() === 1) {
    const monthEnd = new Date(first.getFullYear(), first.getMonth() + 1, 0)
    if (formatDay(monthEnd) === to) {
      const now = today()
      const difference = (first.getFullYear() - now.getFullYear()) * 12 + first.getMonth() - now.getMonth()
      return monthLabel(difference)
    }
  }
  return ''
}

function monthTrend(comparison: ReviewReportComparison): TrendMonth[] {
  const months = comparison.months ?? []
  if (months.length < 2) return []
  const max = Math.max(...months.map(month => month.count))
  return months.map(month => ({
    ...month,
    width: `${(month.count / max) * 100}%`,
  }))
}

function trendAt(index: number): TrendMonth[] {
  return comparisonTrends.value[index] ?? []
}

function trendLabel(month: string): string {
  const match = /^(\d{4})-(\d{2})$/.exec(month)
  return match ? `${match[1]}年${Number(match[2])}月` : month
}

function normalize(result: ReviewReport): ReviewReport {
  const comparisons = Array.isArray(result.comparisons) ? result.comparisons : []
  return { ...result, comparisons, items: result.items.slice(0, MAX_ITEMS) }
}

function describe(cause: unknown): string {
  if (isWorkspaceError(cause, 'REPORT_EMPTY')) return '该范围没有可回顾的已整理内容。'
  if (isWorkspaceError(cause, 'REPORT_STALE')) return '回顾内容已变化，请重新读取后再操作。'
  return '无法读取回顾，请稍后重试。'
}

function fetchReview(
  range: DateRange,
  q: string,
  action: ReviewReportAction = 'view',
  fingerprint?: string,
): Promise<ReviewReport> {
  return reviewReports({
    date_from: range.from,
    date_to: range.to,
    action,
    ...(q ? { q } : {}),
    ...(fingerprint ? { fingerprint } : {}),
  })
}

function isHomeQuery(query: AppliedReview): boolean {
  return !query.q && query.from === homeRange.value.from && query.to === homeRange.value.to
}

async function loadHome(): Promise<void> {
  if (homeBusy.value) return
  const ticket = ++homeRequest
  homeLoading.value = true
  homeError.value = ''
  try {
    const result = await fetchReview(homeRange.value, '')
    if (ticket !== homeRequest) return
    homeReport.value = normalize(result)
  } catch (cause) {
    if (ticket === homeRequest) homeError.value = describe(cause)
  } finally {
    if (ticket === homeRequest) homeLoading.value = false
  }
}

async function restoreHome(): Promise<void> {
  const current = homeReport.value
  if (!current || homeBusy.value) return
  const ticket = ++homeRequest
  homeBusy.value = true
  homeError.value = ''
  try {
    const result = await fetchReview(homeRange.value, '', 'reset', current.fingerprint)
    if (ticket !== homeRequest) return
    homeReport.value = normalize(result)
  } catch (cause) {
    if (ticket === homeRequest) homeError.value = describe(cause)
  } finally {
    if (ticket === homeRequest) homeBusy.value = false
  }
}

async function loadSchedule(): Promise<void> {
  if (!props.ready) return
  const ticket = ++scheduleRequest
  try {
    const result = await reviewSchedule()
    if (ticket !== scheduleRequest) return
    pendingPeriods.value = result.periods
    scheduleFailed.value = result.failed
    scheduleError.value = false
  } catch {
    if (ticket === scheduleRequest) scheduleError.value = true
  }
}

function openReview(period?: ReviewPeriod): void {
  if (!props.ready) return
  preset.value = period ? 'custom' : 'week'
  weekOffset.value = 0
  monthOffset.value = 0
  yearOffset.value = 0
  topicDraft.value = ''
  customFrom.value = period?.date_from ?? ''
  customTo.value = period?.date_to ?? ''
  rangeError.value = ''
  showPage(dialog.value)
  void applyRange(period ? { from: period.date_from, to: period.date_to } : weekRange(0), '')
}

async function applyRange(range: DateRange, q: string): Promise<void> {
  if (busy.value) return
  const ticket = ++requestTicket
  applied.value = { from: range.from, to: range.to, q }
  report.value = null
  error.value = ''
  resetInsight()
  loading.value = true
  try {
    const result = await fetchReview(range, q)
    if (ticket !== requestTicket) return
    report.value = normalize(result)
  } catch (cause) {
    if (ticket === requestTicket) error.value = describe(cause)
  } finally {
    if (ticket === requestTicket) loading.value = false
  }
}

function chooseWeek(offset: number): void {
  if (busy.value) return
  preset.value = 'week'
  weekOffset.value = offset
  void applyRange(weekRange(offset), topicDraft.value.trim())
}

function chooseMonth(offset: number): void {
  if (busy.value) return
  preset.value = 'month'
  monthOffset.value = offset
  void applyRange(monthRange(offset), topicDraft.value.trim())
}

function chooseYear(offset: number): void {
  if (busy.value) return
  const range = yearRange(offset)
  preset.value = 'year'
  yearOffset.value = offset
  customFrom.value = range.from
  customTo.value = range.to
  rangeError.value = ''
  void applyRange(range, topicDraft.value.trim())
}

function selectCustom(): void {
  if (busy.value) return
  preset.value = 'custom'
  if (applied.value) {
    customFrom.value = applied.value.from
    customTo.value = applied.value.to
  }
  rangeError.value = ''
}

function applyCustom(): void {
  if (busy.value) return
  const from = customFrom.value
  const to = customTo.value
  if (!parseDay(from) || !parseDay(to)) {
    rangeError.value = '请选择开始和结束日期。'
    return
  }
  if (from > to) {
    rangeError.value = '开始日期不能晚于结束日期。'
    return
  }
  rangeError.value = ''
  preset.value = 'custom'
  void applyRange({ from, to }, topicDraft.value.trim())
}

function searchTopic(): void {
  const query = applied.value
  if (!query || busy.value) return
  void applyRange({ from: query.from, to: query.to }, topicDraft.value.trim())
}

function filterTopic(name: string): void {
  if (busy.value) return
  topicDraft.value = name
  searchTopic()
}

function retryDialog(): void {
  const query = applied.value
  if (query && !busy.value) void applyRange({ from: query.from, to: query.to }, query.q)
}

function describeInsight(cause: unknown): string {
  if (isWorkspaceError(cause, 'REVIEW_INSIGHT_PREVIEW_EXPIRED')) return '洞察预览已过期，请重新生成预览。'
  if (isWorkspaceError(cause, 'REVIEW_INSIGHT_SOURCES_CHANGED')) return '来源条目已变化，请重新读取回顾后再试。'
  if (isWorkspaceError(cause, 'REVIEW_INSIGHT_CITATION_INVALID')) return '模型返回的来源编号无效，未采用本次结果。'
  if (isWorkspaceError(cause, 'REVIEW_INSIGHT_INVALID_RESPONSE')) return '模型返回的内容不完整，未采用本次结果。'
  if (isWorkspaceError(cause, 'SUMMARY_CLOUD_CONFIG_UNAVAILABLE')) return '尚未为「回顾洞察」配置模型。'
  if (isWorkspaceError(cause, 'SUMMARY_CLOUD_CONFIG_CHANGED')) return '模型配置已变化，请重新生成预览。'
  if (isWorkspaceError(cause, 'SUMMARY_BUDGET_EXCEEDED')) return '本月云端用量已用完，无法继续生成。'
  if (isWorkspaceError(cause, 'SUMMARY_BUSY')) return '已有一次云端请求正在进行，请稍后再试。'
  if (isWorkspaceError(cause, 'SUMMARY_CLOUD_AUTH')) return '云端密钥无效或已过期，请在设置中更新。'
  return '无法生成 AI 洞察，请稍后重试。'
}

function resetInsight(): void {
  insightPreview.value = null
  insightResult.value = null
  insightError.value = ''
}

async function openInsight(): Promise<void> {
  const query = applied.value
  if (!query || busy.value || insightBusy.value) return
  insightBusy.value = true
  insightError.value = ''
  insightPreview.value = null
  insightResult.value = null
  try {
    insightPreview.value = await previewReportInsights({
      date_from: query.from,
      date_to: query.to,
      ...(query.q ? { q: query.q } : {}),
    })
  } catch (cause) {
    insightError.value = describeInsight(cause)
  } finally {
    insightBusy.value = false
  }
}

async function confirmInsight(): Promise<void> {
  const preview = insightPreview.value
  if (!preview?.preview_id || insightBusy.value) return
  insightBusy.value = true
  insightError.value = ''
  try {
    insightResult.value = await generateReportInsights({ preview_id: preview.preview_id })
    insightPreview.value = null
  } catch (cause) {
    insightError.value = describeInsight(cause)
    insightPreview.value = null
  } finally {
    insightBusy.value = false
  }
}

function openInsightSource(source: ReportInsightSource): void {
  const entry = entryMap.value.get(source.entry_id)
  if (!entry) return
  dialog.value?.close()
  emit('openEntry', entry)
}

async function decide(action: 'save' | 'ignore' | 'reset'): Promise<void> {
  const current = report.value
  const query = applied.value
  if (!current || !query || busy.value) return
  const ticket = requestTicket
  deciding.value = true
  error.value = ''
  try {
    const result = await fetchReview(query, query.q, action, current.fingerprint)
    if (ticket !== requestTicket) return
    const next = normalize(result)
    report.value = next
    void loadSchedule()
    if (isHomeQuery(query)) {
      homeReport.value = next
      homeError.value = ''
    }
  } catch (cause) {
    if (ticket === requestTicket) error.value = describe(cause)
  } finally {
    if (ticket === requestTicket) deciding.value = false
  }
}

function onDialogClosed(): void {
  if (deciding.value) return
  emit('close')
  requestTicket += 1
  loading.value = false
  report.value = null
  applied.value = null
  error.value = ''
  rangeError.value = ''
  resetInsight()
}

function entryFor(item: ReviewReportItem): EntrySummary | undefined {
  return entryMap.value.get(item.entry_id)
}

function openItem(item: ReviewReportItem): void {
  const entry = entryFor(item)
  if (!entry) return
  dialog.value?.close()
  emit('openEntry', entry)
}

defineExpose({ openReview })

watch(() => props.ready && !props.dialogOnly, (ready, _, onCleanup) => {
  if (!ready) return
  homeRange.value = weekRange(0)
  void loadHome()
  void loadSchedule()
  const timer = window.setInterval(() => {
    const week = weekRange(0)
    if (!homeBusy.value && week.from !== homeRange.value.from) {
      homeRange.value = week
      homeReport.value = null
      void loadHome()
    }
    void loadSchedule()
  }, 60_000)
  onCleanup(() => {
    window.clearInterval(timer)
    scheduleRequest++
    pendingPeriods.value = []
    scheduleError.value = false
    scheduleFailed.value = false
  })
}, { immediate: true })

onBeforeUnmount(() => {
  homeRequest += 1
  requestTicket += 1
})
</script>

<template>
  <section v-if="!dialogOnly" class="review-home" aria-labelledby="review-home-heading">
    <div class="review-home__head">
      <h3 id="review-home-heading">AI 发现</h3>
      <button type="button" class="button" :disabled="!ready || homeLoading || homeBusy" @click="openReview()">
        查看回顾 ↗
      </button>
    </div>
    <div v-if="scheduleError" class="review-home__error">
      <span role="alert">待查看回顾读取失败</span>
      <button type="button" class="button" @click="loadSchedule">重试</button>
    </div>
    <p v-else-if="scheduleFailed" class="review-muted" role="status">部分回顾生成失败，一分钟内自动重试。</p>
    <div v-if="pendingPeriods.length" class="review-presets" role="group" aria-label="待查看回顾">
      <strong>待查看</strong>
      <button v-for="period in pendingPeriods" :key="period.kind + period.date_from"
        class="button" type="button" :disabled="!ready || busy" @click="openReview(period)">
        {{ period.kind === 'week' ? '周回顾' : '月回顾' }} · {{ period.date_from }} 至 {{ period.date_to }}
      </button>
    </div>
    <p v-if="homeLoading" class="review-muted" role="status">正在汇总本周的整理结果…</p>
    <div v-else-if="homeError" class="review-home__error">
      <p role="alert">{{ homeError }}</p>
      <button type="button" class="button" :disabled="!ready" @click="loadHome">重试</button>
    </div>
    <template v-else-if="homeReport">
      <p class="review-muted">{{ homeRange.from }} 至 {{ homeRange.to }} · {{ homeReport.total }} 条</p>
      <template v-if="homeReport.total">
        <template v-if="homeReport.status === 'ignored'">
          <p class="review-muted">本周回顾已忽略，内容已隐藏。</p>
          <button type="button" class="button" :disabled="homeBusy" @click="restoreHome">恢复显示</button>
        </template>
        <template v-else>
          <ul v-if="homeReport.topics.length" class="review-topics" aria-label="本周 AI 发现主题">
            <li v-for="topic in homeReport.topics.slice(0, 5)" :key="topic.name" class="review-topic">
              <span>{{ topic.name }}</span><span class="review-count">{{ topic.count }}</span>
            </li>
          </ul>
          <p v-else class="review-muted">本周暂无主题。</p>
          <div class="review-home__actions">
            <button type="button" class="button" :disabled="homeBusy" @click="openReview()">
              查看 {{ homeReport.total }} 条发现
            </button>
            <span v-if="homeReport.status === 'saved'" class="review-saved">本周回顾已标记保存。</span>
          </div>
        </template>
      </template>
      <p v-else class="review-muted">本周暂无 AI 整理结果。开启自动整理后，这里会汇总主题和条数。</p>
    </template>
  </section>

  <Teleport to="body">
    <dialog ref="dialog" class="confirmation-dialog review-dialog" aria-labelledby="review-dialog-title"
      @cancel="deciding && $event.preventDefault()" @close="onDialogClosed">
      <header class="dialog__header">
        <h2 id="review-dialog-title">AI 回顾</h2>
        <button type="button" class="button" :disabled="deciding" @click="dialog?.close()">关闭</button>
      </header>
      <div class="review-body">
        <section class="review-scope" aria-label="回顾范围">
          <div class="review-presets" role="group" aria-label="快速范围">
            <button type="button" class="button" :aria-pressed="preset === 'week' && weekOffset === -1"
              :disabled="busy" @click="chooseWeek(-1)">上周</button>
            <button type="button" class="button" :aria-pressed="preset === 'week' && weekOffset === 0"
              :disabled="busy" @click="chooseWeek(0)">本周</button>
            <button type="button" class="button" :aria-pressed="preset === 'month' && monthOffset === -1"
              :disabled="busy" @click="chooseMonth(-1)">上月</button>
            <button type="button" class="button" :aria-pressed="preset === 'month' && monthOffset === 0"
              :disabled="busy" @click="chooseMonth(0)">本月</button>
            <button type="button" class="button" :aria-pressed="preset === 'year' && yearOffset === 0"
              :disabled="busy" @click="chooseYear(0)">今年</button>
            <button type="button" class="button" :aria-pressed="preset === 'year' && yearOffset === -1"
              :disabled="busy" @click="chooseYear(-1)">去年</button>
            <button type="button" class="button" :aria-pressed="preset === 'custom'"
              :disabled="busy" @click="selectCustom">自选</button>
          </div>

          <div v-if="preset === 'week'" class="review-nav" role="group" aria-label="按周翻阅">
            <button type="button" class="button" :disabled="busy" @click="chooseWeek(weekOffset - 1)">上一周</button>
            <span>{{ weekOffsetText }}</span>
            <button type="button" class="button" :disabled="busy" @click="chooseWeek(weekOffset + 1)">下一周</button>
          </div>
          <div v-else-if="preset === 'month'" class="review-nav" role="group" aria-label="按月翻阅">
            <button type="button" class="button" :disabled="busy" @click="chooseMonth(monthOffset - 1)">上一月</button>
            <span>{{ monthOffsetText }}</span>
            <button type="button" class="button" :disabled="busy" @click="chooseMonth(monthOffset + 1)">下一月</button>
          </div>
          <div v-else-if="preset === 'year'" class="review-nav year-view" role="group" aria-label="按年翻阅">
            <button type="button" class="button" :disabled="busy" @click="chooseYear(yearOffset - 1)">上一年</button>
            <span>{{ yearOffsetText }} · {{ appliedDateRange }}</span>
            <button type="button" class="button" :disabled="busy" @click="chooseYear(yearOffset + 1)">下一年</button>
          </div>

          <form v-if="preset === 'custom'" class="review-custom" @submit.prevent="applyCustom">
            <label>开始日期<input v-model="customFrom" type="date" required /></label>
            <label>结束日期<input v-model="customTo" type="date" required /></label>
            <button type="submit" class="button button--primary" :disabled="busy">应用自选范围</button>
          </form>

          <form class="review-topic" @submit.prevent="searchTopic">
            <label>专题词
              <input v-model="topicDraft" type="search" maxlength="128" autocomplete="off"
                placeholder="人名、项目或主题" />
            </label>
            <button type="submit" class="button" :disabled="busy || !applied">检索</button>
          </form>
          <p v-if="rangeError" class="review-error" role="alert">{{ rangeError }}</p>
        </section>

        <section class="review-results" aria-labelledby="review-results-title" :aria-busy="busy">
          <div class="review-results__head">
            <h3 id="review-results-title">
              {{ appliedDateRange }}<template v-if="appliedLabel"> · {{ appliedLabel }}</template>
            </h3>
            <p v-if="applied?.q" class="review-muted">专题词「{{ applied.q }}」</p>
          </div>

          <p v-if="loading && !report" class="review-muted" role="status">正在读取本机整理结果…</p>
          <div v-else-if="error && !report" class="review-message" role="alert">
            <p>{{ error }}</p>
            <button type="button" class="button" :disabled="busy" @click="retryDialog">重试</button>
          </div>
          <template v-else-if="report">
            <div v-if="error" class="review-message" role="alert">
              <p>{{ error }}</p>
              <button type="button" class="button" :disabled="busy" @click="retryDialog">重新读取</button>
            </div>
            <template v-if="report.status === 'ignored'">
              <p class="review-muted">本次回顾已忽略，内容已隐藏。</p>
              <button type="button" class="button" :disabled="busy" @click="decide('reset')">恢复显示</button>
            </template>
            <p v-else-if="!report.total" class="review-muted">
              该范围内暂无已整理的 AI 发现。可调整日期或专题词后重试。
            </p>
            <template v-else>
              <div class="review-decision">
                <span class="review-status">{{ statusLabels[report.status] }}</span>
                <button v-if="report.status === 'new'" type="button" class="button button--primary"
                  :disabled="busy" @click="decide('save')">保存回顾</button>
                <button v-if="report.status === 'saved'" type="button" class="button"
                  :disabled="busy" @click="decide('reset')">取消保存</button>
                <button type="button" class="button" :disabled="busy" @click="decide('ignore')">忽略本次</button>
              </div>
              <section class="review-insights" aria-labelledby="review-insights-title">
                <div class="review-insights__head">
                  <h4 id="review-insights-title">AI 洞察</h4>
                  <button v-if="!insightPreview && !insightResult" type="button" class="button"
                    :disabled="busy || insightBusy" @click="openInsight">
                    {{ insightBusy ? '正在准备…' : '生成 AI 洞察' }}
                  </button>
                  <button v-else type="button" class="button" :disabled="insightBusy" @click="resetInsight">
                    收起
                  </button>
                </div>
                <p v-if="insightError" class="review-error" role="alert">{{ insightError }}</p>
                <div v-if="insightPreview" class="review-insight-confirm">
                  <p v-if="insightBlocked" class="review-muted">{{ insightBlocked }}</p>
                  <template v-else>
                    <p class="review-muted">{{ insightMeta }}</p>
                    <p class="review-muted">
                      仅发送本期已整理摘要（第 {{ insightPreview.sources[0]?.day }} 至
                      {{ insightPreview.sources[insightPreview.sources.length - 1]?.day }}，
                      共 {{ insightPreview.total }} 条<template v-if="insightPreview.omitted > 0">，另有 {{ insightPreview.omitted }} 条省略</template>），
                      不读取正文。确认后才会发起云端请求。
                    </p>
                    <div class="review-insights__actions">
                      <button type="button" class="button button--primary" :disabled="insightBusy"
                        @click="confirmInsight">{{ insightBusy ? '正在生成…' : '确认并生成' }}</button>
                      <button type="button" class="button" :disabled="insightBusy" @click="resetInsight">取消</button>
                    </div>
                  </template>
                </div>
                <div v-else-if="insightResult" class="review-insight-result">
                  <p v-if="insightResult.focus" class="review-insight-focus">{{ insightResult.focus }}</p>
                  <ul v-if="insightResult.themes.length" class="review-topics" aria-label="洞察主题">
                    <li v-for="theme in insightResult.themes" :key="theme" class="review-topic">{{ theme }}</li>
                  </ul>
                  <section v-for="group in insightGroups" :key="group.key" class="review-insight-group"
                    :aria-label="group.title">
                    <h5>{{ group.title }}</h5>
                    <ul>
                      <li v-for="(line, index) in group.lines" :key="index">
                        <span>{{ line.text }}</span>
                        <span class="review-count">{{ line.sources.map(number => `[${number}]`).join(' ') }}</span>
                      </li>
                    </ul>
                  </section>
                  <details class="review-insight-sources">
                    <summary>来源 · {{ insightResult.sources.length }} 条</summary>
                    <ol>
                      <li v-for="source in insightResult.sources" :key="source.number">
                        <button type="button" class="button" :disabled="!entryMap.has(source.entry_id)"
                          @click="openInsightSource(source)">
                          [{{ source.number }}] {{ source.day }} · {{ source.title || '未命名条目' }}
                        </button>
                      </li>
                    </ol>
                  </details>
                  <p class="review-muted">
                    内容由模型依据上述摘要生成，引用编号对应来源列表，请核对后再采用。
                  </p>
                </div>
              </section>
              <p class="review-muted">
                共 {{ report.total }} 条<template v-if="report.total > report.items.length">，显示前 {{ report.items.length }} 条</template>。
              </p>
              <ul v-if="report.topics.length" class="review-topics" aria-label="本期主题">
                <li v-for="topic in report.topics" :key="topic.name">
                  <button type="button" class="review-topic-button" :disabled="busy" @click="filterTopic(topic.name)">
                    {{ topic.name }}<span class="review-count">{{ topic.count }}</span>
                  </button>
                </li>
              </ul>
              <section v-if="annualScope && annualClues.length" class="review-comparisons review-annual"
                aria-labelledby="review-annual-title">
                <h4 id="review-annual-title">年度线索</h4>
                <p class="review-muted">跨月份出现的主题与成长线索，可跳转核对全年最早和最近的来源。</p>
                <ul class="review-annual__list">
                  <li v-for="clue in annualClues" :key="clue.name">
                    <button type="button" class="review-topic-button" :disabled="busy" @click="filterTopic(clue.name)">
                      {{ clue.name }}<span class="review-count">{{ clue.months?.length ?? 0 }} 个月 · {{ clue.count }} 条</span>
                    </button>
                    <span class="review-muted">{{ clue.first.day }} 至 {{ clue.last.day }}</span>
                    <button type="button" class="button" :disabled="!entryFor(clue.first)"
                      @click="openItem(clue.first)">最早来源</button>
                    <button type="button" class="button" :disabled="!entryFor(clue.last)"
                      @click="openItem(clue.last)">最近来源</button>
                  </li>
                </ul>
              </section>
              <section v-if="goalClues.length" class="review-comparisons review-goals"
                aria-labelledby="review-goals-title">
                <h4 id="review-goals-title">{{ annualScope ? '年度目标线索' : '目标线索' }}</h4>
                <p class="review-muted">
                  {{ annualScope ? '对照年内计划与后续同主题记录，核实全年目标进展。' : '对照计划与后续同主题记录，核实目标进展。' }}
                </p>
                <details v-for="(goal, index) in goalClues" :key="`${goal.origin.entry_id}:${goal.origin.version}:${index}`"
                  class="review-comparison" :open="index === 0">
                  <summary>
                    <span class="review-comparison__name">{{ goal.topic || goal.origin.title || '未命名目标' }}</span>
                    <span class="review-count">
                      {{ goal.latest ? `最新同主题 · ${goal.latest.day}` : '暂无后续同主题记录' }}
                    </span>
                  </summary>
                  <div class="review-comparison__pair">
                    <article>
                      <header>
                        <time :datetime="goal.origin.day">{{ goal.origin.day }}</time>
                        <strong>{{ goal.origin.title || '未命名条目' }}</strong>
                        <span class="review-tag">原始计划</span>
                      </header>
                      <p>{{ goal.origin.summary }}</p>
                      <button type="button" class="button" :disabled="!entryFor(goal.origin)"
                        @click="openItem(goal.origin)">
                        {{ entryFor(goal.origin) ? '查看原始计划' : '原文不在当前列表' }}
                      </button>
                    </article>
                    <article v-if="goal.latest">
                      <header>
                        <time :datetime="goal.latest.day">{{ goal.latest.day }}</time>
                        <strong>{{ goal.latest.title || '未命名条目' }}</strong>
                        <span class="review-tag">最新同主题</span>
                      </header>
                      <p>{{ goal.latest.summary }}</p>
                      <button type="button" class="button" :disabled="!entryFor(goal.latest)"
                        @click="openItem(goal.latest)">
                        {{ entryFor(goal.latest) ? '查看最新同主题记录' : '原文不在当前列表' }}
                      </button>
                    </article>
                    <article v-else class="review-goal__empty">
                      <p class="review-muted">未找到后续同主题记录。</p>
                    </article>
                  </div>
                </details>
              </section>
              <section v-if="report.comparisons.length" class="review-comparisons"
                aria-labelledby="review-comparisons-title">
                <h4 id="review-comparisons-title">{{ annualScope ? '全年跨月主题' : '跨记录对照' }}</h4>
                <p class="review-muted">
                  {{ annualScope ? '按月份跨度排列全年主题，对照最早和最近的来源摘要。' : '以相同关键词或标签对照最早和最近的摘要。' }}
                </p>
                <details v-for="(comparison, index) in report.comparisons" :key="comparison.name"
                  class="review-comparison" :open="index === 0">
                  <summary>
                    <span class="review-comparison__name">{{ comparison.name }}</span>
                    <span class="review-count">{{ comparison.count }} 条 · {{ comparison.days }} 天</span>
                  </summary>
                  <div class="review-comparison__pair">
                    <article>
                      <header>
                        <time :datetime="comparison.first.day">{{ comparison.first.day }}</time>
                        <strong>{{ comparison.first.title || '未命名条目' }}</strong>
                      </header>
                      <p>{{ comparison.first.summary }}</p>
                      <button type="button" class="button" :disabled="!entryFor(comparison.first)"
                        @click="openItem(comparison.first)">
                        {{ entryFor(comparison.first) ? '查看最早原文' : '原文不在当前列表' }}
                      </button>
                    </article>
                    <article>
                      <header>
                        <time :datetime="comparison.last.day">{{ comparison.last.day }}</time>
                        <strong>{{ comparison.last.title || '未命名条目' }}</strong>
                      </header>
                      <p>{{ comparison.last.summary }}</p>
                      <button type="button" class="button" :disabled="!entryFor(comparison.last)"
                        @click="openItem(comparison.last)">
                        {{ entryFor(comparison.last) ? '查看最近原文' : '原文不在当前列表' }}
                      </button>
                    </article>
                  </div>
                  <div v-if="trendAt(index).length" class="review-trend">
                    <p class="review-muted">所选范围最近 {{ trendAt(index).length }} 个有记录月份</p>
                    <ul class="review-trend__bars" :aria-label="`${comparison.name} 月度条数`">
                      <li v-for="month in trendAt(index)" :key="month.month">
                        <span class="review-trend__label">{{ trendLabel(month.month) }}</span>
                        <span class="review-trend__bar" aria-hidden="true">
                          <span :style="{ width: month.width }"></span>
                        </span>
                        <span class="review-count">{{ month.count }} 条</span>
                      </li>
                    </ul>
                  </div>
                </details>
              </section>
              <ol class="review-list">
                <li v-for="item in report.items" :key="`${item.entry_id}:${item.version}`">
                  <article class="review-item">
                    <header>
                      <time :datetime="item.day">{{ item.day }}</time>
                      <strong>{{ item.title || '未命名条目' }}</strong>
                      <span v-if="item.category" class="review-tag">{{ item.category }}</span>
                    </header>
                    <p>{{ item.summary }}</p>
                    <p v-if="item.keywords.length" class="review-muted">关键词 · {{ item.keywords.join('、') }}</p>
                    <p v-if="item.tags.length" class="review-muted">标签 · {{ item.tags.join('、') }}</p>
                    <button type="button" class="button" :disabled="!entryFor(item)" @click="openItem(item)">
                      {{ entryFor(item) ? '跳回原文' : '原文不在当前列表' }}
                    </button>
                  </article>
                </li>
              </ol>
              <p class="review-note">
                保存和忽略只对当前日期范围、专题词及所列原文版本有效。原文更新或范围变化后需重新确认。
                内容来自已授权且非私密的自动整理结果，不读取正文，也不新增云端调用。
              </p>
            </template>
          </template>
        </section>
      </div>
    </dialog>
  </Teleport>
</template>

<style scoped>
.review-home {
  margin-top: 1.25rem;
  padding: 0;
  border: 0;
}
.review-home h3 { margin: 0; font: bold 18px var(--serif); }
.review-home__head {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  justify-content: space-between;
  gap: .5rem;
}
.review-home__actions {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: .5rem;
}
.review-home__error {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: .5rem;
  margin-top: .45rem;
}
.review-home__error p { margin: 0; color: var(--error); }
.review-muted {
  margin: .4rem 0;
  color: var(--muted);
  font-size: .85rem;
  overflow-wrap: anywhere;
}
.review-saved { color: var(--muted); font-size: .8rem; }
.review-topics {
  display: flex;
  flex-wrap: wrap;
  gap: .35rem;
  margin: .5rem 0;
  padding: 0;
  list-style: none;
}
.review-topic,
.review-topic-button {
  display: inline-flex;
  align-items: baseline;
  gap: .3rem;
  padding: .1rem .5rem;
  border: 1px solid var(--line);
  border-radius: 999px;
  background: var(--surface);
  font-size: .8rem;
  overflow-wrap: anywhere;
}
.review-topic-button:hover:not(:disabled) { background: var(--hover); }
.review-count {
  color: var(--muted);
  font-size: .75rem;
  font-variant-numeric: tabular-nums;
}
.review-comparisons {
  margin: .8rem 0 0;
  padding: .65rem .75rem;
  border: 1px solid var(--line);
  border-radius: 5px;
  background: var(--chrome);
}
.review-comparisons h4 { margin: 0; font-size: .92rem; }
.review-annual__list {
  display: grid;
  gap: .4rem;
  margin: .5rem 0 0;
  padding: 0;
  list-style: none;
}
.review-annual__list li {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: .4rem;
}
.review-comparison {
  margin-top: .5rem;
  padding-top: .5rem;
  border-top: 1px solid var(--line);
}
.review-comparison summary {
  display: flex;
  flex-wrap: wrap;
  align-items: baseline;
  gap: .3rem .6rem;
  cursor: pointer;
  overflow-wrap: anywhere;
}
.review-comparison__name { font-weight: 600; }
.review-comparison__pair {
  display: grid;
  grid-template-columns: repeat(auto-fit, minmax(13rem, 1fr));
  gap: .6rem;
  margin-top: .55rem;
}
.review-comparison__pair article {
  padding: .55rem .65rem;
  border: 1px solid var(--line);
  border-radius: 5px;
  background: var(--surface);
}
.review-comparison__pair header {
  display: flex;
  flex-wrap: wrap;
  align-items: baseline;
  gap: .3rem .6rem;
}
.review-comparison__pair header time {
  color: var(--muted);
  font-size: .8rem;
  font-variant-numeric: tabular-nums;
}
.review-comparison__pair header strong { overflow-wrap: anywhere; }
.review-comparison__pair p {
  margin: .4rem 0;
  overflow-wrap: anywhere;
  white-space: pre-wrap;
}
.review-goal__empty p { margin: 0; }
.review-trend { margin-top: .55rem; }
.review-trend__bars {
  display: grid;
  gap: .25rem;
  margin: .3rem 0 0;
  padding: 0;
  list-style: none;
}
.review-trend__bars li {
  display: grid;
  grid-template-columns: minmax(4.5rem, auto) minmax(0, 1fr) auto;
  align-items: center;
  gap: .45rem;
  font-size: .78rem;
}
.review-trend__label {
  color: var(--muted);
  font-variant-numeric: tabular-nums;
  white-space: nowrap;
}
.review-trend__bar {
  display: block;
  height: .5rem;
  border-radius: 999px;
  background: var(--line);
  overflow: hidden;
}
.review-trend__bar span {
  display: block;
  height: 100%;
  border-radius: inherit;
  background: var(--accent);
}
.confirmation-dialog.review-dialog {
  width: min(54rem, calc(100% - 2rem));
  max-height: calc(100dvh - 2rem);
}
.confirmation-dialog.review-dialog[open] { display: flex; flex-direction: column; }
.review-body {
  flex: 1;
  min-height: 0;
  overflow: auto;
  padding: .9rem 1rem 1.1rem;
  scrollbar-gutter: stable;
}
.review-scope {
  display: grid;
  gap: .55rem;
  padding-bottom: .8rem;
  border-bottom: 1px solid var(--line);
}
.review-presets,
.review-nav {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: .4rem;
}

.review-nav span { color: var(--muted); font-size: .85rem; }
.review-custom,
.review-topic {
  display: flex;
  flex-wrap: wrap;
  align-items: end;
  gap: .5rem;
}
.review-custom label,
.review-topic label {
  display: grid;
  flex: 1 1 9rem;
  gap: .2rem;
  min-width: 0;
  color: var(--muted);
  font-size: .8rem;
}
.review-topic label { flex-basis: 14rem; }
.review-custom input,
.review-topic input {
  width: 100%;
  min-width: 0;
  min-height: 32px;
  padding: 3px 7px;
  border: 1px solid var(--border);
  border-radius: 4px;
  background: var(--surface);
}
.review-error { margin: 0; color: var(--error); font-size: .82rem; }
.review-results { margin-top: .8rem; }
.review-results__head h3 { margin: 0; font-size: 1rem; overflow-wrap: anywhere; }
.review-decision {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: .45rem;
  margin: .6rem 0;
}
.review-status {
  padding: .1rem .5rem;
  border: 1px solid var(--line);
  border-radius: 999px;
  color: var(--muted);
  font-size: .78rem;
}
.review-insights {
  margin: .6rem 0;
  padding: .6rem .75rem;
  border: 1px solid var(--line);
  border-radius: 5px;
  background: var(--chrome);
}
.review-insights__head {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  justify-content: space-between;
  gap: .45rem;
}
.review-insights__head h4 { margin: 0; font-size: .92rem; }
.review-insight-confirm { display: grid; gap: .3rem; }
.review-insights__actions { display: flex; flex-wrap: wrap; gap: .45rem; }
.review-insight-focus {
  margin: .5rem 0;
  font-weight: 600;
  overflow-wrap: anywhere;
}
.review-insight-group { margin: .5rem 0 0; }
.review-insight-group h5 {
  margin: .4rem 0 .2rem;
  color: var(--muted);
  font-size: .85rem;
}
.review-insight-group ul {
  display: grid;
  gap: .35rem;
  margin: .2rem 0;
  padding-left: 1rem;
}
.review-insight-group li {
  display: flex;
  flex-wrap: wrap;
  align-items: baseline;
  gap: .3rem .5rem;
  overflow-wrap: anywhere;
}
.review-insight-sources { margin-top: .6rem; }
.review-insight-sources summary {
  color: var(--muted);
  font-size: .82rem;
  cursor: pointer;
}
.review-insight-sources ol {
  display: grid;
  gap: .3rem;
  margin: .4rem 0 0;
  padding-left: 1rem;
}
.review-list {
  display: grid;
  gap: .6rem;
  margin: .6rem 0 0;
  padding: 0;
  list-style: none;
}
.review-item {
  padding: .65rem .75rem;
  border: 1px solid var(--line);
  border-radius: 5px;
}
.review-item header {
  display: flex;
  flex-wrap: wrap;
  align-items: baseline;
  gap: .4rem .6rem;
}
.review-item header time {
  color: var(--muted);
  font-size: .8rem;
  font-variant-numeric: tabular-nums;
}
.review-item header strong { overflow-wrap: anywhere; }
.review-item p {
  margin: .4rem 0;
  overflow-wrap: anywhere;
  white-space: pre-wrap;
}
.review-tag {
  padding: 0 .35rem;
  border: 1px solid var(--line);
  border-radius: 3px;
  color: var(--muted);
  font-size: .75rem;
}
.review-note {
  margin-top: .9rem;
  padding-top: .6rem;
  border-top: 1px solid var(--line);
  color: var(--muted);
  font-size: .78rem;
}
.review-message {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: .5rem;
}
.review-message p { margin: 0; color: var(--error); }
@media (max-width: 640px) {
  .review-presets .button,
  .review-decision .button,
  .review-insights__actions .button { flex: 1 1 auto; }
  .review-results__head h3 { font-size: .95rem; }
  .review-trend__bars li { grid-template-columns: minmax(4rem, auto) minmax(0, 1fr) auto; gap: .35rem; }
}
</style>
