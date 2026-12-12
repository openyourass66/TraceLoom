<script setup lang="ts">
import { computed, onBeforeUnmount, ref, watch } from 'vue'
import {
  isWorkspaceError,
  reviewReports,
  type EntrySummary,
  type ReviewReport,
  type ReviewReportAction,
  type ReviewReportItem,
} from './workspace'

const props = defineProps<{ entries: EntrySummary[]; ready: boolean }>()
const emit = defineEmits<{ openEntry: [EntrySummary] }>()

const MAX_ITEMS = 100
const WEEK_MS = 7 * 24 * 60 * 60 * 1000

interface DateRange {
  from: string
  to: string
}

interface AppliedReview extends DateRange {
  q: string
}

const dialog = ref<HTMLDialogElement | null>(null)
const homeReport = ref<ReviewReport | null>(null)
const homeLoading = ref(false)
const homeBusy = ref(false)
const homeError = ref('')
const homeRange = weekRange(0)
let homeRequest = 0

const preset = ref<'week' | 'month' | 'custom'>('week')
const weekOffset = ref(0)
const monthOffset = ref(0)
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

const busy = computed(() => loading.value || deciding.value)
const entryMap = computed(() => new Map<string, EntrySummary>(
  props.entries.map((entry): [string, EntrySummary] => [entry.id, entry]),
))
const appliedLabel = computed(() => (applied.value ? rangeLabel(applied.value.from, applied.value.to) : ''))
const appliedDateRange = computed(() => (applied.value ? `${applied.value.from} 至 ${applied.value.to}` : ''))
const weekOffsetText = computed(() => weekLabel(weekOffset.value))
const monthOffsetText = computed(() => monthLabel(monthOffset.value))
const statusLabels = { new: '未标记', saved: '已保存', ignored: '已忽略' } as const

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

function rangeLabel(from: string, to: string): string {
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

function normalize(result: ReviewReport): ReviewReport {
  const comparisons = Array.isArray(result.comparisons) ? result.comparisons : []
  return { ...result, comparisons, items: result.items.slice(0, MAX_ITEMS) }
}

function describe(cause: unknown): string {
  if (isWorkspaceError(cause, 'REPORT_EMPTY')) return '该范围没有可回顾的已整理内容。'
  if (isWorkspaceError(cause, 'REPORT_STALE')) return '回顾内容已变化，请重新读取后再操作。'
  return '无法读取周月回顾，请稍后重试。'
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
  return !query.q && query.from === homeRange.from && query.to === homeRange.to
}

async function loadHome(): Promise<void> {
  if (homeBusy.value) return
  const ticket = ++homeRequest
  homeLoading.value = true
  homeError.value = ''
  try {
    const result = await fetchReview(homeRange, '')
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
    const result = await fetchReview(homeRange, '', 'reset', current.fingerprint)
    if (ticket !== homeRequest) return
    homeReport.value = normalize(result)
  } catch (cause) {
    if (ticket === homeRequest) homeError.value = describe(cause)
  } finally {
    if (ticket === homeRequest) homeBusy.value = false
  }
}

function openReview(): void {
  if (!props.ready) return
  preset.value = 'week'
  weekOffset.value = 0
  monthOffset.value = 0
  topicDraft.value = ''
  customFrom.value = ''
  customTo.value = ''
  rangeError.value = ''
  dialog.value?.showModal()
  void applyRange(weekRange(0), '')
}

async function applyRange(range: DateRange, q: string): Promise<void> {
  if (busy.value) return
  const ticket = ++requestTicket
  applied.value = { from: range.from, to: range.to, q }
  report.value = null
  error.value = ''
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
  requestTicket += 1
  loading.value = false
  report.value = null
  applied.value = null
  error.value = ''
  rangeError.value = ''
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

watch(() => props.ready, (ready) => {
  if (ready) void loadHome()
}, { immediate: true })

onBeforeUnmount(() => {
  homeRequest += 1
  requestTicket += 1
})
</script>

<template>
  <section class="review-home" aria-labelledby="review-home-heading">
    <div class="review-home__head">
      <h3 id="review-home-heading">AI 发现</h3>
      <button type="button" class="button" :disabled="!ready || homeLoading || homeBusy" @click="openReview">
        打开周月回顾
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
            <button type="button" class="button" :disabled="homeBusy" @click="openReview">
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
        <h2 id="review-dialog-title">周月回顾</h2>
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
              <section v-if="report.comparisons.length" class="review-comparisons"
                aria-labelledby="review-comparisons-title">
                <h4 id="review-comparisons-title">跨记录对照</h4>
                <p class="review-muted">以相同关键词或标签对照最早和最近的摘要。</p>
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
  padding: .75rem .85rem;
  border: 1px solid var(--line);
  border-radius: 6px;
  background: var(--chrome);
}
.review-home h3 { margin: 0; font-size: 1rem; }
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
.review-presets .button[aria-pressed="true"] {
  border-color: var(--accent);
  background: var(--active);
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
  border: 1px solid #cbd3df;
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
  .review-decision .button { flex: 1 1 auto; }
  .review-results__head h3 { font-size: .95rem; }
}
</style>
