<script setup lang="ts">
import { computed, nextTick, onBeforeUnmount, onMounted, ref, watch } from 'vue'
import ModelPicker from './ModelPicker.vue'
import RedactionToggle from './RedactionToggle.vue'
import {
  getEntry,
  memoryCandidateGenerate,
  memoryCandidatePreview,
  memoryCandidateCancel,
  queueMemory,
  summaryBudget,
  summaryStatus,
  workspaceErrorText,
  type CandidatePreview,
  type CandidateResult,
  type SummaryUsage,
} from './workspace'
import type { PrivacyLevel } from './workspace'

const props = defineProps<{ entryId: string; version: number; privacyLevel: PrivacyLevel }>()
const profileId = ref('')
const redact = ref(true)
const emit = defineEmits<{ close: []; 'use-draft': [result: CandidateResult] }>()

const MIN_SELECTION = 1
const MAX_SELECTION = 2_000
const USD_MICRO_UNIT = 1_000_000
const USD_CENTS_IN_MICROS = 10_000
const USD_LIMIT_MICROS = 10_000_000_000
const USD_LIMIT = USD_LIMIT_MICROS / USD_MICRO_UNIT

interface CandidateSelection {
  start: number
  end: number
  excerpt: string
  length: number
}

interface SelectionRead {
  range: CandidateSelection | null
  error: string
}

const dialog = ref<HTMLDialogElement | null>(null)
const closeButton = ref<HTMLButtonElement | null>(null)
const sourceInput = ref<HTMLTextAreaElement | null>(null)

const sourceLoading = ref(false)
const sourceError = ref('')
const sourceTitle = ref('')
const sourceBody = ref('')
const displayBody = ref('')
const collapsedLineBreaks = ref<number[]>([])

const selectionLength = ref(0)
const selectionError = ref('')
const selectionNotice = ref('')

const usage = ref<SummaryUsage | null>(null)
const limitInput = ref<string | number>('0.00')
const preview = ref<CandidatePreview | null>(null)
const frozenSelection = ref<CandidateSelection | null>(null)
const requestedSelection = ref<CandidateSelection | null>(null)
const result = ref<CandidateResult | null>(null)

const statusLoading = ref(false)
const previewLoading = ref(false)
const budgetSaving = ref(false)
const generating = ref(false)
const queueing = ref(false)
const queueNotice = ref('')

const statusError = ref('')
const previewError = ref('')
const budgetError = ref('')
const limitError = ref('')
const generateError = ref('')
const budgetNotice = ref('')

let sourceRequest = 0
let statusRequest = 0
let previewRequest = 0
let budgetRequest = 0
let generateRequest = 0

const busy = computed(() =>
  statusLoading.value || previewLoading.value || budgetSaving.value || generating.value || queueing.value,
)
const pendingLimit = computed(() => parseUsdInput(String(limitInput.value)))
const budgetPending = computed(() =>
  Boolean(usage.value) &&
  (pendingLimit.value === null || pendingLimit.value !== usage.value?.monthly_limit),
)
const insufficient = computed(() =>
  Boolean(
    preview.value &&
    usage.value &&
    usage.value.available < preview.value.estimated_points,
  ),
)
const previewTitle = computed(() =>
  preview.value?.outbound?.title ?? preview.value?.source.title ?? '',
)
const previewExcerpt = computed(() =>
  preview.value?.outbound?.excerpt ?? preview.value?.source.excerpt ?? frozenSelection.value?.excerpt ?? '',
)
const canGenerate = computed(() => {
  const current = preview.value
  return Boolean(
    current &&
    current.preview_id &&
    current.configured &&
    usage.value &&
    usage.value.available >= current.estimated_points &&
    !budgetPending.value &&
    frozenSelection.value &&
    !insufficient.value &&
    !busy.value &&
    !sourceLoading.value &&
    !generateError.value,
  )
})

function formatPoints(value: number): string {
  return new Intl.NumberFormat('zh-CN', { maximumFractionDigits: 0 }).format(value)
}

function formatUsd(value: number): string {
  const usd = value / USD_MICRO_UNIT
  return new Intl.NumberFormat('zh-CN', {
    style: 'currency',
    currency: 'USD',
    currencyDisplay: 'narrowSymbol',
    minimumFractionDigits: 2,
    maximumFractionDigits: 6,
  }).format(usd)
}

function formatUsdInput(value: number): string {
  return (value / USD_MICRO_UNIT).toFixed(2)
}

function parseUsdInput(value: string): number | null {
  const text = value.trim()
  if (!/^\d+(?:\.\d{1,2})?$/.test(text)) return null
  const [whole, fraction = ''] = text.split('.')
  const cents = Number(whole) * 100 + Number(fraction.padEnd(2, '0').slice(0, 2))
  if (!Number.isSafeInteger(cents) || cents < 0 || cents > USD_LIMIT * 100) return null
  return cents * USD_CENTS_IN_MICROS
}

function isSourceBoundary(source: string, index: number): boolean {
  if (index <= 0 || index >= source.length) return true
  const before = source.charCodeAt(index - 1)
  const after = source.charCodeAt(index)
  return !(
    before >= 0xd800 &&
    before <= 0xdbff &&
    after >= 0xdc00 &&
    after <= 0xdfff
  )
}

/** Convert a UTF-16 boundary to a Python Unicode code-point offset. */
function scalarOffset(source: string, index: number): number {
  let utf16 = 0
  let count = 0
  while (utf16 < index) {
    const codePoint = source.codePointAt(utf16)
    if (codePoint === undefined) return -1
    utf16 += codePoint > 0xffff ? 2 : 1
    count += 1
  }
  return utf16 === index ? count : -1
}

// A textarea collapses each CRLF into one LF. Each collapsed line break
// strictly before the displayed boundary adds one UTF-16 unit in the original.
function sourceOffset(displayOffset: number): number {
  const lineBreaks = collapsedLineBreaks.value
  let low = 0
  let high = lineBreaks.length
  while (low < high) {
    const middle = Math.floor((low + high) / 2)
    if (lineBreaks[middle] < displayOffset) low = middle + 1
    else high = middle
  }
  return displayOffset + low
}

function readSelection(): SelectionRead {
  const input = sourceInput.value
  const source = sourceBody.value
  if (!input || !source) {
    return { range: null, error: '原文尚未载入，请稍后重试。' }
  }
  const displayStart = input.selectionStart
  const displayEnd = input.selectionEnd
  if (displayStart === null || displayEnd === null || displayStart === displayEnd) {
    return { range: null, error: '请先在原文中选中一段文字。' }
  }
  if (
    displayStart < 0 ||
    displayEnd > input.value.length ||
    displayStart > displayEnd
  ) {
    return { range: null, error: '无法识别当前选段，请重新选择。' }
  }
  const sourceStart = sourceOffset(displayStart)
  const sourceEnd = sourceOffset(displayEnd)
  if (
    sourceStart >= sourceEnd ||
    !isSourceBoundary(source, sourceStart) ||
    !isSourceBoundary(source, sourceEnd)
  ) {
    return { range: null, error: '无法把选段映射回原文，请重新选择。' }
  }
  const start = scalarOffset(source, sourceStart)
  const end = scalarOffset(source, sourceEnd)
  if (start < 0 || end < 0 || start >= end) {
    return { range: null, error: '无法把选段映射回原文，请重新选择。' }
  }
  const excerpt = source.slice(sourceStart, sourceEnd)
  const length = end - start
  if (length < MIN_SELECTION) {
    return { range: null, error: '请先在原文中选中一段文字。' }
  }
  if (length > MAX_SELECTION) {
    return { range: null, error: `选段最多可包含 ${formatPoints(MAX_SELECTION)} 个字符。` }
  }
  if (!excerpt.trim()) {
    return { range: null, error: '选段不能只有空白字符。' }
  }
  return {
    range: { start, end, excerpt, length },
    error: '',
  }
}

function selectionMatches(target: CandidateSelection, current: CandidateSelection): boolean {
  return target.start === current.start && target.end === current.end
}

function clearOutput(notice = ''): void {
  const ticket = preview.value?.preview_id
  if (ticket) void memoryCandidateCancel(ticket).catch(() => undefined)
  preview.value = null
  result.value = null
  queueNotice.value = ''
  frozenSelection.value = null
  requestedSelection.value = null
  generateError.value = ''
  previewError.value = ''
  selectionNotice.value = notice
}

function handleSelectionChange(): void {
  const current = readSelection()
  selectionLength.value = current.range?.length ?? 0

  if (
    previewLoading.value &&
    requestedSelection.value &&
    (!current.range || !selectionMatches(requestedSelection.value, current.range))
  ) {
    previewRequest += 1
    previewLoading.value = false
    requestedSelection.value = null
    selectionNotice.value = '选段已变更，请重新预览。'
  }

  const frozen = frozenSelection.value
  if (
    (preview.value || result.value) &&
    frozen &&
    (!current.range || !selectionMatches(frozen, current.range))
  ) {
    clearOutput('选段已变更，请重新预览。')
  }
}

async function loadSource(): Promise<void> {
  const ticket = ++sourceRequest
  sourceLoading.value = true
  sourceError.value = ''
  try {
    const entry = await getEntry(props.entryId)
    if (ticket !== sourceRequest) return
    if (entry.deleted_at) {
      sourceError.value = '原文已移至废纸篓，无法生成记忆候选。'
      return
    }
    if (entry.kind === 'memory') {
      sourceError.value = '记忆条目不能作为记忆候选的原文。'
      return
    }
    if (entry.private && entry.privacy_level !== 'private') {
      sourceError.value = '私密条目不能生成记忆候选。'
      return
    }
    if (entry.version !== props.version) {
      sourceError.value = '原文已更新，请关闭后重新打开条目。'
      return
    }
    sourceTitle.value = entry.title
    sourceBody.value = entry.body
    const lineBreaks: number[] = []
    displayBody.value = entry.body.replace(/\r\n?/g, (lineBreak, index: number) => {
      if (lineBreak.length === 2) lineBreaks.push(index - lineBreaks.length)
      return '\n'
    })
    collapsedLineBreaks.value = lineBreaks
    void nextTick(() => sourceInput.value?.focus())
  } catch {
    if (ticket === sourceRequest) {
      sourceError.value = '无法载入原文，请稍后重试。'
    }
  } finally {
    if (ticket === sourceRequest) sourceLoading.value = false
  }
}

function describeCandidateError(
  error: unknown,
  stage: 'status' | 'preview' | 'budget' | 'generate',
): string {
  const messages: Record<string, string> = {
    CANDIDATE_PREVIEW_EXPIRED: '记忆候选预览已失效，请重新预览选段。',
    CANDIDATE_SOURCE_PRIVATE: '记忆候选已拦截私密原文。',
    CANDIDATE_SOURCE_CHANGED: '原文已更新，请关闭后重新打开条目。',
    CANDIDATE_SOURCE_UNAVAILABLE: '原文已不可用，请选择其他条目。',
    CANDIDATE_FORGOTTEN: '选段与同一原文版本中已遗忘记忆的出处重叠，不能再次生成记忆候选。',
    CANDIDATE_INVALID_RANGE: '选段范围无效，或超过 2,000 个字符，请重新选择原文。',
    CANDIDATE_INVALID_RESPONSE: '服务商返回了无法识别的候选格式，请重新预览。',
    SUMMARY_BUDGET_EXCEEDED: '可用额度不足，请在「文件 → 模型设置 → 预算与费用」核对每日和本月限额，然后重新预览。',
    SUMMARY_BUDGET_INVALID: '美元预算必须保留两位小数，且不超过 10,000 美元。',
    SUMMARY_BUSY: '这次云端预览已提交，请刷新用量后重新预览。',
    SUMMARY_UNCERTAIN: '云端请求状态待核对，本次预留继续占用月度美元额度。',
    SUMMARY_USAGE_UNAVAILABLE: '无法读取美元额度账本，请稍后重试。',
    SUMMARY_CLOUD_CONFIG_UNAVAILABLE: '所选模型配置不可用。请检查模型设置或 CC Switch 后再重新预览。',
    SUMMARY_CLOUD_CONFIG_CHANGED: '所选模型配置已变更，请重新预览并确认。',
    SUMMARY_CLOUD_AUTH: '服务商鉴权失败，请检查模型配置与 API 密钥。',
    SUMMARY_CLOUD_UNAVAILABLE: '暂时无法连接所选服务商，请稍后重新预览。',
    SUMMARY_CLOUD_REJECTED: '服务商拒绝了本次记忆候选请求，请稍后重新预览。',
    CLOUD_AUDIT_UNAVAILABLE: '无法写入本机发送记录，请检查资料库后重试。',
  }
  const fallback: Record<'status' | 'preview' | 'budget' | 'generate', string> = {
    status: '无法读取美元额度状态，请重试。',
    preview: '无法生成记忆候选预览，请重试。',
    budget: '无法保存月度美元预算，请重试。',
    generate: '记忆候选生成失败，请重新预览。',
  }
  return messages[workspaceErrorText(error).trim()] ?? fallback[stage]
}

async function loadStatus(): Promise<void> {
  const ticket = ++statusRequest
  statusLoading.value = true
  statusError.value = ''
  try {
    const next = await summaryStatus('deepseek')
    if (ticket !== statusRequest) return
    if (next.mode && next.mode !== 'deepseek') {
      statusError.value = '服务返回的额度模式不一致，请重试。'
      return
    }
    usage.value = next
    limitInput.value = formatUsdInput(next.monthly_limit)
  } catch (error) {
    if (ticket === statusRequest) {
      statusError.value = describeCandidateError(error, 'status')
    }
  } finally {
    if (ticket === statusRequest) statusLoading.value = false
  }
}

async function requestPreview(): Promise<void> {
  if (previewLoading.value || generating.value) return
  const selected = readSelection()
  if (!selected.range) {
    selectionError.value = selected.error
    void nextTick(() => sourceInput.value?.focus())
    return
  }

  selectionError.value = ''
  selectionNotice.value = ''
  previewError.value = ''
  generateError.value = ''
  clearOutput()
  requestedSelection.value = selected.range
  selectionLength.value = selected.range.length

  const ticket = ++previewRequest
  const expected = selected.range
  previewLoading.value = true
  try {
    const next = await memoryCandidatePreview(
      props.entryId,
      props.version,
      expected.start,
      expected.end,
      props.privacyLevel === 'private',
      profileId.value || undefined,
      redact.value,
    )
    if (ticket !== previewRequest) {
      if (next.preview_id) void memoryCandidateCancel(next.preview_id).catch(() => undefined)
      return
    }
    if (next.usage.mode && next.usage.mode !== 'deepseek') {
      previewError.value = '服务返回的额度模式不一致，请重试。'
      return
    }
    const current = readSelection()
    if (!current.range || !selectionMatches(expected, current.range)) {
      selectionNotice.value = '选段已变更，请重新预览。'
      return
    }
    if (
      next.source.entry_id !== props.entryId ||
      next.source.version !== props.version ||
      next.source.start !== expected.start ||
      next.source.end !== expected.end ||
      next.source.excerpt !== expected.excerpt
    ) {
      previewError.value = '服务返回的选段与当前选择不一致，请重新预览。'
      return
    }
    preview.value = next
    frozenSelection.value = expected
    usage.value = next.usage
    limitInput.value = formatUsdInput(next.usage.monthly_limit)
    statusError.value = ''
  } catch (error) {
    if (ticket === previewRequest) {
      previewError.value = describeCandidateError(error, 'preview')
    }
  } finally {
    if (ticket === previewRequest) {
      previewLoading.value = false
      requestedSelection.value = null
    }
  }
}

async function saveBudget(): Promise<void> {
  if (busy.value) return
  const value = parseUsdInput(String(limitInput.value))
  if (value === null) {
    limitError.value = '请输入 0 到 10,000 之间的金额，最多两位小数。'
    return
  }
  limitError.value = ''
  budgetError.value = ''
  budgetNotice.value = ''
  const ticket = ++budgetRequest
  budgetSaving.value = true
  try {
    const next = await summaryBudget(value, 'deepseek')
    if (ticket !== budgetRequest) return
    if (next.mode && next.mode !== 'deepseek') {
      budgetError.value = '服务返回的额度模式不一致，请重试。'
      return
    }
    usage.value = next
    limitInput.value = formatUsdInput(next.monthly_limit)
    statusError.value = ''
    budgetNotice.value = '已保存本月美元预算。'
  } catch (error) {
    if (ticket === budgetRequest) {
      budgetError.value = describeCandidateError(error, 'budget')
    }
  } finally {
    if (ticket === budgetRequest) budgetSaving.value = false
  }
}

async function generate(): Promise<void> {
  const current = preview.value
  const frozen = frozenSelection.value
  if (!canGenerate.value || !current?.preview_id || !frozen) return
  const selected = readSelection().range
  if (!selected || !selectionMatches(frozen, selected)) {
    handleSelectionChange()
    return
  }
  const ticket = ++generateRequest
  generating.value = true
  generateError.value = ''
  try {
    const next = await memoryCandidateGenerate(current.preview_id)
    if (ticket !== generateRequest) return
    if (
      next.source.entry_id !== props.entryId ||
      next.source.version !== props.version ||
      frozen !== frozenSelection.value ||
      next.source.start !== frozen.start ||
      next.source.end !== frozen.end ||
      next.source.excerpt !== frozen.excerpt
    ) {
      generateError.value = '服务返回的来源与当前选段不一致，请重新预览。'
      return
    }
    queueNotice.value = ''
    result.value = next
    usage.value = next.usage
  } catch (error) {
    if (ticket === generateRequest) {
      generateError.value = describeCandidateError(error, 'generate')
      void loadStatus()
    }
  } finally {
    if (ticket === generateRequest) generating.value = false
  }
}

async function enqueue(): Promise<void> {
  const source = result.value?.source ?? preview.value?.source
  if (!source?.excerpt || busy.value) return
  const candidate = result.value?.candidate
  queueing.value = true
  try {
    await queueMemory(source, candidate?.title || source.title || '原文选段', candidate?.body || source.excerpt)
    queueNotice.value = '已加入首页的待审核记忆。'
  } catch {
    queueNotice.value = '无法加入待审核，请重新核对来源。'
  } finally {
    queueing.value = false
  }
}

function useAsDraft(): void {
  const current = result.value
  if (!current?.candidate || busy.value) return
  dialog.value?.close()
  emit('use-draft', current)
}

function closeDialog(): void {
  dialog.value?.close()
}

watch([profileId, redact], () => {
  previewRequest += 1
  previewLoading.value = false
  requestedSelection.value = null
  clearOutput()
})

onMounted(() => {
  dialog.value?.showModal()
  void nextTick(() => closeButton.value?.focus())
  void loadStatus()
  void loadSource()
})

onBeforeUnmount(() => {
  clearOutput()
  sourceRequest += 1
  statusRequest += 1
  previewRequest += 1
  budgetRequest += 1
  generateRequest += 1
})
</script>

<template>
  <Teleport to="body">
    <dialog
      ref="dialog"
      class="confirmation-dialog candidate-dialog"
      aria-labelledby="candidate-dialog-title"
      @cancel="generating && $event.preventDefault()"
      @close="emit('close')"
    >
      <header class="dialog__header">
        <h2 id="candidate-dialog-title">记忆候选</h2>
        <button ref="closeButton" type="button" class="button" :disabled="generating" @click="closeDialog">
          关闭
        </button>
      </header>

      <div class="candidate-body">
        <section class="candidate-source-section" aria-labelledby="candidate-source-title">
          <h3 id="candidate-source-title">选段</h3>
          <p class="candidate-hint">
            从原文中选中 {{ formatPoints(MIN_SELECTION) }}–{{ formatPoints(MAX_SELECTION) }} 个字符。
            发送预览只在本机准备，仅在确认后发送云端请求。
          </p>

          <p v-if="sourceLoading" class="candidate-status" role="status">正在读取原文…</p>
          <div v-else-if="sourceError" class="candidate-error" role="alert">
            <p>{{ sourceError }}</p>
            <button type="button" class="button" :disabled="sourceLoading" @click="loadSource">
              重试读取原文
            </button>
          </div>
          <template v-else>
            <p class="candidate-source-meta">
              <strong>{{ sourceTitle || '未命名条目' }}</strong>
              <span>来源版本 v{{ props.version }}</span>
            </p>
            <textarea
              ref="sourceInput"
              class="candidate-source-text"
              :value="displayBody"
              :disabled="generating"
              readonly
              spellcheck="false"
              aria-label="原文，可选中一段用于记忆候选"
              @select="handleSelectionChange"
              @mouseup="handleSelectionChange"
              @keyup="handleSelectionChange"
            ></textarea>
            <p class="candidate-hint" role="status">
              {{ selectionLength
                ? `已选 ${formatPoints(selectionLength)} 个原文 Unicode 字符。`
                : '在原文中拖选，或按住 Shift 用方向键选择。' }}
            </p>
            <p v-if="selectionNotice" class="candidate-notice" role="status">{{ selectionNotice }}</p>
            <p v-if="selectionError" class="candidate-error-text" role="alert">{{ selectionError }}</p>
            <div class="candidate-actions">
              <button
                type="button"
                class="button"
                :disabled="busy || sourceLoading || !sourceBody"
                @click="requestPreview"
              >
                {{ previewLoading ? '正在准备预览…' : privacyLevel === 'private' ? '授权本次选段预览' : '预览选段' }}
              </button>
            </div>
          </template>
        </section>

        <section class="candidate-budget" aria-labelledby="candidate-budget-title">
          <h3 id="candidate-budget-title">云端预算</h3>
          <ModelPicker v-model="profileId" task="memory_candidate" :disabled="busy" />
          <RedactionToggle v-model="redact" :disabled="busy" />
          <p class="candidate-hint">与摘要共享同一个云端美元账本，每个自然月单独设定。</p>

          <p v-if="statusLoading" class="candidate-status" role="status">正在读取美元额度状态…</p>
          <div v-else-if="statusError" class="candidate-error" role="alert">
            <p>{{ statusError }}</p>
            <button type="button" class="button" :disabled="busy" @click="loadStatus">重试读取状态</button>
          </div>

          <dl v-if="usage" class="candidate-usage" aria-label="当月美元额度">
            <div>
              <dt>当月</dt>
              <dd>{{ usage.month }}</dd>
            </div>
            <div>
              <dt>已结算</dt>
              <dd>{{ formatUsd(usage.spent) }}</dd>
            </div>
            <div>
              <dt>待核对</dt>
              <dd>{{ formatUsd(usage.reserved) }}</dd>
            </div>
            <div>
              <dt>可用</dt>
              <dd>{{ formatUsd(usage.available) }}</dd>
            </div>
            <div>
              <dt>月度预算</dt>
              <dd>{{ formatUsd(usage.monthly_limit) }}</dd>
            </div>
          </dl>

          <form class="candidate-budget-form" @submit.prevent="saveBudget">
            <label for="candidate-monthly-limit">月度美元预算</label>
            <div class="candidate-budget-row">
              <input
                id="candidate-monthly-limit"
                v-model="limitInput"
                type="number"
                min="0"
                :max="USD_LIMIT"
                step="0.01"
                required
                inputmode="decimal"
                :disabled="busy"
                :aria-invalid="limitError ? 'true' : undefined"
                @input="limitError = ''"
              />
              <button type="submit" class="button" :disabled="busy">保存预算</button>
            </div>
            <p class="candidate-hint">0 到 10,000 美元，最多两位小数，默认为零美元。</p>
            <p v-if="budgetPending" class="candidate-hint" role="status">请保存调整后的预算。</p>
            <p v-if="limitError" class="candidate-error-text" role="alert">{{ limitError }}</p>
            <p v-if="budgetError" class="candidate-error-text" role="alert">{{ budgetError }}</p>
            <p v-if="budgetNotice" class="candidate-notice" role="status">{{ budgetNotice }}</p>
          </form>
        </section>

        <section v-if="!result" class="candidate-preview" aria-labelledby="candidate-preview-title">
          <h3 id="candidate-preview-title">发送预览</h3>

          <p v-if="previewLoading" class="candidate-status" role="status">正在准备记忆候选预览…</p>
          <div v-else-if="previewError" class="candidate-error" role="alert">
            <p>{{ previewError }}</p>
            <button type="button" class="button" :disabled="busy" @click="requestPreview">重新预览选段</button>
          </div>
          <template v-else-if="preview">
            <dl class="candidate-facts">
              <div>
                <dt>服务</dt>
                <dd>{{ preview.provider || '未配置' }}</dd>
              </div>
              <div>
                <dt>模型</dt>
                <dd>{{ preview.model || '未提供' }}</dd>
              </div>
              <div>
                <dt>费用预留上限</dt>
                <dd>{{ formatUsd(preview.estimated_points) }}</dd>
              </div>
              <div>
                <dt>可用预算</dt>
                <dd>{{ usage ? formatUsd(usage.available) : '未读取' }}</dd>
              </div>
              <div>
                <dt>配置</dt>
                <dd>{{ preview.configured ? '已检测到可用配置' : '未检测到可用配置' }}</dd>
              </div>
            </dl>
            <p class="candidate-hint">发送至 {{ preview.endpoint }}</p>

            <p v-if="!preview.configured" class="candidate-warning" role="note">
              所选模型配置不可用，无法生成记忆候选。
            </p>
            <p v-else-if="!preview.preview_id" class="candidate-warning" role="note">
              当前选段尚未形成可发送预览，请调整选段后重新预览。
            </p>
            <p v-if="insufficient" class="candidate-warning" role="alert">
              可用额度不足，请在「文件 → 模型设置 → 预算与费用」核对每日和本月限额，然后重新预览。
            </p>

            <div class="candidate-source">
              <p class="candidate-label">将发送的标题与本地来源版本</p>
              <p class="candidate-source-title">
                {{ previewTitle || sourceTitle || '未命名条目' }}
                <span class="candidate-source-version">v{{ preview.source.version }}</span>
              </p>
              <p class="candidate-label">将发送的精确片段</p>
              <pre v-if="previewExcerpt" class="candidate-source-excerpt">{{ previewExcerpt }}</pre>
              <p v-else class="candidate-hint">没有可显示的片段。</p>
            </div>

            <p class="candidate-consent" role="note">
              仅点击下方确认按钮，才会把本预览中的标题和片段发送给所示服务商。
              账本先按费用上限保守预留，生成后按模型实报用量估算结算；结果不明确时保留待核对。
            </p>
          </template>
          <div v-else class="candidate-empty">
            <p class="candidate-hint">选中原文后点击「预览选段」，先确认将发送的内容与预算。</p>
          </div>
        </section>

        <div v-if="generateError" class="candidate-error" role="alert">
          <p>{{ generateError }}</p>
          <button type="button" class="button" :disabled="busy" @click="requestPreview">重新预览选段</button>
        </div>

        <section v-if="result" class="candidate-result" aria-live="polite">
          <h3>记忆候选结果</h3>
          <template v-if="result.candidate">
            <p class="candidate-label">建议标题</p>
            <p class="candidate-result-title">{{ result.candidate.title || '未命名记忆' }}</p>
            <p class="candidate-label">建议正文</p>
            <pre class="candidate-result-text">{{ result.candidate.body }}</pre>
          </template>
          <p v-else class="candidate-warning" role="status">
            未提取到可写入的记忆，未生成候选草稿。
          </p>
          <p class="candidate-label">来源</p>
          <p class="candidate-source-title">
            {{ result.source.title || sourceTitle || '未命名条目' }}
            <span class="candidate-source-version">v{{ result.source.version }}</span>
          </p>
          <pre v-if="result.source.excerpt" class="candidate-source-excerpt">{{ result.source.excerpt }}</pre>
          <p class="candidate-hint">
            本次实际结算后可用：{{ formatUsd(result.usage.available) }}。结果只保留在本机当前对话框中。
          </p>
        </section>
      </div>

      <footer class="candidate-footer">
        <p class="candidate-hint">
          {{ queueNotice || '加入待审核仅保存在本机，确认后才会成为记忆。' }}
        </p>
        <button v-if="result?.candidate || preview?.source" type="button" class="button" :disabled="busy" @click="enqueue">
          {{ result?.candidate ? '候选待审核' : '选段待审核' }}
        </button>
        <button
          v-if="!result"
          type="button"
          class="button button--primary"
          :disabled="!canGenerate"
          :aria-busy="generating"
          @click="generate"
        >
          {{ generating ? '正在生成…' : '确认并生成' }}
        </button>
        <button
          v-else-if="result.candidate"
          type="button"
          class="button button--primary"
          :disabled="busy"
          @click="useAsDraft"
        >
          用作记忆草稿
        </button>
      </footer>
    </dialog>
  </Teleport>
</template>

<style scoped>
.confirmation-dialog.candidate-dialog {
  width: min(820px, calc(100vw - 2rem));
  max-height: calc(100dvh - 2rem);
}
.confirmation-dialog.candidate-dialog[open] {
  display: flex;
  flex-direction: column;
}
.candidate-dialog .dialog__header,
.candidate-footer { flex: none; }
.candidate-body {
  flex: 1;
  min-height: 0;
  overflow: auto;
  padding: 12px 16px;
  scrollbar-gutter: stable;
}
.candidate-source-section,
.candidate-budget {
  margin: 0 0 14px;
  padding-bottom: 14px;
  border-bottom: 1px solid var(--line);
}
.candidate-source-section h3,
.candidate-budget h3,
.candidate-preview h3,
.candidate-result h3 {
  margin: 0 0 8px;
  font-size: 14px;
  font-weight: 650;
}
.candidate-status { margin: 8px 0 0; color: var(--muted); font-size: 13px; }
.candidate-source-meta {
  display: flex;
  flex-wrap: wrap;
  align-items: baseline;
  gap: 5px 10px;
  margin: 0 0 7px;
}
.candidate-source-meta span { color: var(--muted); font-size: 12px; }
.candidate-source-text {
  display: block;
  width: 100%;
  min-height: 12rem;
  max-height: 32vh;
  padding: 8px 10px;
  border: 1px solid var(--border);
  border-radius: 4px;
  background: var(--surface);
  color: var(--text);
  font-family: "Cascadia Mono", Consolas, "Microsoft YaHei UI", monospace;
  font-size: 13px;
  line-height: 1.6;
  resize: vertical;
  white-space: pre-wrap;
  overflow: auto;
  user-select: text;
}
.candidate-source-text:focus-visible { border-color: var(--accent); outline: 1px solid var(--accent); }
.candidate-actions { display: flex; flex-wrap: wrap; gap: 8px; margin-top: 8px; }
.candidate-hint {
  margin: 5px 0 0;
  color: var(--muted);
  font-size: 12px;
  line-height: 1.5;
  overflow-wrap: anywhere;
}
.candidate-label { margin: 0 0 4px; color: var(--muted); font-size: 12px; }
.candidate-error {
  margin: 8px 0 12px;
  padding: 8px 10px;
  border: 1px solid var(--error-line);
  border-radius: 4px;
  background: var(--error-bg);
}
.candidate-error p { margin: 0 0 7px; overflow-wrap: anywhere; }
.candidate-error p:last-child { margin-bottom: 0; }
.candidate-error-text { margin: 6px 0 0; color: var(--error); font-size: 13px; }
.candidate-notice { margin: 6px 0 0; color: var(--accent); font-size: 13px; }
.candidate-warning {
  margin: 8px 0 0;
  color: var(--warning);
  font-size: 13px;
  overflow-wrap: anywhere;
}
.candidate-usage,
.candidate-facts {
  display: grid;
  grid-template-columns: repeat(auto-fit, minmax(7.2rem, 1fr));
  gap: 6px;
  margin: 8px 0 10px;
}
.candidate-usage > div,
.candidate-facts > div {
  min-width: 0;
  padding: 6px 8px;
  border: 1px solid var(--line);
  border-radius: 4px;
  background: var(--sidebar);
}
.candidate-usage dt,
.candidate-facts dt { color: var(--muted); font-size: 12px; }
.candidate-usage dd,
.candidate-facts dd {
  margin: 2px 0 0;
  font-variant-numeric: tabular-nums;
  overflow-wrap: anywhere;
}
.candidate-budget-form { margin-top: 8px; }
.candidate-budget-form > label { display: block; margin-bottom: 5px; color: var(--muted); font-size: 13px; }
.candidate-budget-row { display: flex; flex-wrap: wrap; gap: 8px; }
.candidate-budget-row input {
  flex: 1 1 10rem;
  min-width: 0;
  min-height: 32px;
  padding: 3px 7px;
  border: 1px solid var(--border);
  border-radius: 4px;
  background: var(--surface);
}
.candidate-budget-row input[aria-invalid="true"] { border-color: var(--error); }
.candidate-source { margin-top: 10px; }
.candidate-source-title {
  margin: 0 0 7px;
  font-weight: 600;
  overflow-wrap: anywhere;
}
.candidate-source-version { color: var(--muted); font-weight: 400; font-size: 12px; }
.candidate-source-excerpt,
.candidate-result-text {
  margin: 0 0 8px;
  padding: 8px 10px;
  border: 1px solid var(--line);
  border-radius: 4px;
  background: var(--chrome);
  font: inherit;
  font-size: 13px;
  line-height: 1.6;
  white-space: pre-wrap;
  overflow-wrap: anywhere;
  overflow: auto;
}
.candidate-source-excerpt { max-height: 9rem; }
.candidate-consent {
  margin: 10px 0 0;
  padding: 7px 10px;
  border: 1px solid var(--warning-line);
  border-radius: 4px;
  background: var(--warning-bg);
  color: var(--warning);
  font-size: 12px;
  line-height: 1.6;
}
.candidate-empty { margin-top: 8px; }
.candidate-empty .candidate-hint { margin: 0; }
.candidate-result {
  margin-top: 14px;
  padding-top: 12px;
  border-top: 1px solid var(--line);
}
.candidate-result-title {
  margin: 0 0 8px;
  font-size: 15px;
  font-weight: 600;
  overflow-wrap: anywhere;
}
.candidate-result-text { max-height: 16rem; background: var(--sidebar); }
.candidate-footer {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  justify-content: flex-end;
  gap: 8px 12px;
  padding: 10px 16px 12px;
  border-top: 1px solid var(--line);
}
.candidate-footer .candidate-hint { flex: 1 1 14rem; margin: 0; }
@media (max-width: 600px) {
  .confirmation-dialog.candidate-dialog {
    width: calc(100vw - 1rem);
    max-height: calc(100dvh - 1rem);
  }
  .candidate-body { padding: 10px 12px; }
  .candidate-footer { padding: 9px 12px 10px; }
  .candidate-usage,
  .candidate-facts { grid-template-columns: repeat(2, minmax(0, 1fr)); }
}
</style>
