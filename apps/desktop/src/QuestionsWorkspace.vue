<script setup lang="ts">
import { useWorkspacePage } from './workspacePage'
import { computed, nextTick, onBeforeUnmount, onMounted, ref, watch } from 'vue'
import ModelPicker from './ModelPicker.vue'
import RedactionToggle from './RedactionToggle.vue'
import {
  questionGenerate,
  questionPreview,
  questionCancel,
  questionSaveNote,
  summaryBudget,
  summaryStatus,
  workspaceErrorText,
  type QuestionPreview,
  type QuestionResult,
  type QuestionSource,
  type SummaryUsage,
} from './workspace'

const emit = defineEmits<{
  chat: []
  close: []
  'open-source': [source: { entry_id: string; version: number }]
  saved: []
}>()

const QUESTION_LIMIT = 500
const KEYWORD_LIMIT = 128
const USD_MICRO_UNIT = 1_000_000
const USD_CENTS_IN_MICROS = 10_000
const USD_LIMIT_MICROS = 10_000_000_000
const USD_LIMIT = USD_LIMIT_MICROS / USD_MICRO_UNIT

const showPage = useWorkspacePage('assistant')
const dialog = ref<HTMLDialogElement | null>(null)
const questionInput = ref<HTMLTextAreaElement | null>(null)
const question = ref('')
const keywords = ref('')
const includePrivate = ref(false)
const profileId = ref('')
const redact = ref(true)
const usage = ref<SummaryUsage | null>(null)
const preview = ref<QuestionPreview | null>(null)
const result = ref<QuestionResult | null>(null)
const selectedIds = ref<string[]>([])
const limitInput = ref<string | number>('0.00')

const statusLoading = ref(false)
const previewLoading = ref(false)
const budgetSaving = ref(false)
const generating = ref(false)
const saveNoteBusy = ref(false)

const statusError = ref('')
const questionError = ref('')
const previewError = ref('')
const budgetError = ref('')
const limitError = ref('')
const generateError = ref('')
const budgetNotice = ref('')
const saveNoteError = ref('')
const saveNoteExpired = ref(false)
const savedNote = ref<{ id: string; title: string; version: number } | null>(null)

let statusRequest = 0
let previewRequest = 0
let budgetRequest = 0
let generateRequest = 0
let saveNoteRequest = 0

const questionLength = computed(() => Array.from(question.value.trim()).length)
const keywordLength = computed(() => Array.from(keywords.value.trim()).length)
const busy = computed(() =>
  statusLoading.value ||
  previewLoading.value ||
  budgetSaving.value ||
  generating.value ||
  saveNoteBusy.value,
)
const pendingLimit = computed(() => parseUsdInput(String(limitInput.value)))
const budgetPending = computed(() =>
  Boolean(usage.value) &&
  (pendingLimit.value === null || pendingLimit.value !== usage.value?.monthly_limit),
)
const selectedCount = computed(() => {
  const current = preview.value
  if (!current) return 0
  return current.sources.filter((source) => selectedIds.value.includes(source.id)).length
})
const budgetShort = computed(() =>
  Boolean(
    preview.value &&
    usage.value &&
    usage.value.available < preview.value.estimated_points,
  ),
)
const canSend = computed(() => {
  const current = preview.value
  return Boolean(
    current &&
    current.preview_id &&
    current.configured &&
    selectedCount.value > 0 &&
    usage.value &&
    usage.value.available >= current.estimated_points &&
    !budgetPending.value &&
    !busy.value &&
    !generateError.value,
  )
})
const canSaveNote = computed(() => {
  const current = result.value
  return Boolean(
    current &&
    !current.insufficient &&
    current.save_id &&
    !savedNote.value &&
    !saveNoteExpired.value &&
    !busy.value,
  )
})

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

function endpointHost(endpoint?: string | null): string {
  if (!endpoint) return ''
  try {
    return new URL(endpoint).host
  } catch {
    return endpoint
  }
}

function describeQuestionError(
  error: unknown,
  stage: 'status' | 'preview' | 'budget' | 'generate' | 'save',
): string {
  const text = workspaceErrorText(error).trim()
  if (stage === 'save') {
    const saveMessages: Record<string, string> = {
      QUESTION_SAVE_EXPIRED: '此回答已过期或已保存。请先查看笔记列表。',
      QUESTION_SOURCE_CHANGED: '来源原文已更新，无法保存为私人笔记，请重新查找资料并生成回答。',
      QUESTION_SOURCE_UNAVAILABLE: '部分来源已不可用，无法保存为私人笔记，请重新查找资料并生成回答。',
      QUESTION_SOURCE_PRIVATE: '来源隐私等级已变更，无法保存为私人笔记，请重新查找资料并生成回答。',
      QUESTION_INVALID_RESPONSE: '回答内容无法保存为笔记，请重新查找资料并生成回答。',
    }
    if (saveMessages[text]) return saveMessages[text]
    for (const [code, message] of Object.entries(saveMessages)) {
      if (text.includes(code)) return message
    }
    return '无法保存为私人笔记，请重试。'
  }
  const messages: Record<string, string> = {
    QUESTION_PREVIEW_EXPIRED: '问答预览已失效，请重新查找资料。',
    QUESTION_SOURCE_CHANGED: '原文已更新，请重新查找资料后再发送。',
    QUESTION_SOURCE_PRIVATE: '问答只能使用非私密资料，已拦截私密原文。',
    QUESTION_SOURCE_UNAVAILABLE: '部分引用资料已不可用，请重新查找资料。',
    QUESTION_SELECTION_INVALID: '所选引用无效，请重新查找资料后再试。',
    QUESTION_CITATION_INVALID: '回答引用了不支持的来源，已拒绝展示。',
    QUESTION_INVALID_RESPONSE: '回答格式无法识别，已拒绝展示。',
    QUESTION_INVALID: '问题或关键词不符合要求，请修改后重试。',
    SUMMARY_SOURCE_PRIVATE: '问答已拦截私密原文。',
    SUMMARY_SOURCE_CHANGED: '原文已更新，请重新查找资料后再发送。',
    SUMMARY_SOURCE_UNAVAILABLE: '原文已不可用，请重新查找资料。',
    SUMMARY_SOURCE_EMPTY: '没有可供问答使用的原文内容。',
    SUMMARY_BUDGET_EXCEEDED: '可用额度不足，请在「文件 → 模型设置 → 预算与费用」核对每日和本月限额，然后重新查找资料。',
    SUMMARY_BUDGET_INVALID: '美元预算必须保留两位小数，且不超过 10,000 美元。',
    SUMMARY_PREVIEW_EXPIRED: '问答预览已失效，请重新查找资料。',
    SUMMARY_BUSY: '这次问答请求已提交，请刷新用量后重试。',
    SUMMARY_UNCERTAIN: '云端请求状态待核对，本次预留继续占用月度美元额度。',
    SUMMARY_USAGE_UNAVAILABLE: '无法读取美元额度账本，请稍后重试。',
    SUMMARY_CLOUD_CONFIG_UNAVAILABLE: '所选模型配置不可用。请检查模型设置或 CC Switch 后再重新查找资料。',
    SUMMARY_CLOUD_CONFIG_CHANGED: '所选模型配置已变更，请重新查找资料并确认。',
    SUMMARY_CLOUD_AUTH: '服务商鉴权失败，请检查模型配置与 API 密钥。',
    SUMMARY_CLOUD_UNAVAILABLE: '暂时无法连接所选服务商，请稍后重新查找资料。',
    SUMMARY_CLOUD_REJECTED: '服务商拒绝了本次问答请求，请稍后重新查找资料。',
    CLOUD_AUDIT_UNAVAILABLE: '无法写入本机发送记录，请检查资料库后重试。',
    SUMMARY_CLOUD_NO_TEXT: '服务商未返回有效回答；本次实报用量已结算，请重新查找资料。',
    SUMMARY_FAILED: '问答失败，请重新查找资料。',
  }
  const fallback: Record<'status' | 'preview' | 'budget' | 'generate', string> = {
    status: '无法读取美元额度状态，请重试。',
    preview: '无法查找资料，请重试。',
    budget: '无法保存月度美元预算，请重试。',
    generate: '问答请求失败，请重新查找资料。',
  }
  return messages[text] ?? fallback[stage]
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
      statusError.value = describeQuestionError(error, 'status')
    }
  } finally {
    if (ticket === statusRequest) statusLoading.value = false
  }
}

async function findSources(): Promise<void> {
  if (previewLoading.value || generating.value) return

  const text = question.value.trim()
  const keywordText = keywords.value.trim()
  const textLength = Array.from(text).length
  if (textLength === 0) {
    questionError.value = '请输入问题。'
    void nextTick(() => questionInput.value?.focus())
    return
  }
  if (textLength > QUESTION_LIMIT) {
    questionError.value = `问题不能超过 ${QUESTION_LIMIT} 字。`
    void nextTick(() => questionInput.value?.focus())
    return
  }
  if (Array.from(keywordText).length > KEYWORD_LIMIT) {
    questionError.value = `关键词不能超过 ${KEYWORD_LIMIT} 字。`
    return
  }

  questionError.value = ''
  previewError.value = ''
  generateError.value = ''
  budgetNotice.value = ''
  discardPreview()
  result.value = null
  selectedIds.value = []
  resetSaveNote()

  const ticket = ++previewRequest
  const target = text
  previewLoading.value = true
  try {
    const next = await questionPreview(
      target, keywordText, includePrivate.value, profileId.value || undefined, redact.value,
    )
    if (ticket !== previewRequest) {
      if (next.preview_id) void questionCancel(next.preview_id).catch(() => undefined)
      return
    }
    if (next.usage?.mode && next.usage.mode !== 'deepseek') {
      previewError.value = '服务返回的额度模式不一致，请重试。'
      return
    }
    preview.value = next
    usage.value = next.usage
    if (next.usage) limitInput.value = formatUsdInput(next.usage.monthly_limit)
    selectedIds.value = next.sources.filter((source) => !source.private).map((source) => source.id)
    statusError.value = ''
  } catch (error) {
    if (ticket === previewRequest) {
      previewError.value = describeQuestionError(error, 'preview')
    }
  } finally {
    if (ticket === previewRequest) previewLoading.value = false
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
      budgetError.value = describeQuestionError(error, 'budget')
    }
  } finally {
    if (ticket === budgetRequest) budgetSaving.value = false
  }
}

async function send(): Promise<void> {
  const current = preview.value
  if (!canSend.value || !current || !current.preview_id) return

  const sourceIds = current.sources
    .filter((source) => selectedIds.value.includes(source.id))
    .map((source) => source.id)
  if (sourceIds.length === 0) return

  const ticket = ++generateRequest
  generating.value = true
  generateError.value = ''
  try {
    const next = await questionGenerate(current.preview_id, sourceIds)
    if (ticket !== generateRequest) return
    resetSaveNote()
    result.value = next
    usage.value = next.usage
  } catch (error) {
    if (ticket === generateRequest) {
      generateError.value = describeQuestionError(error, 'generate')
      void loadStatus()
    }
  } finally {
    if (ticket === generateRequest) generating.value = false
  }
}

function resetSaveNote(): void {
  saveNoteRequest += 1
  saveNoteBusy.value = false
  savedNote.value = null
  saveNoteError.value = ''
  saveNoteExpired.value = false
}

async function saveNote(): Promise<void> {
  const current = result.value
  if (!canSaveNote.value || !current?.save_id) return
  const saveId = current.save_id
  const ticket = ++saveNoteRequest
  saveNoteBusy.value = true
  saveNoteError.value = ''
  try {
    const entry = await questionSaveNote(saveId)
    if (ticket !== saveNoteRequest) return
    savedNote.value = { id: entry.id, title: entry.title, version: entry.version }
    emit('saved')
  } catch (error) {
    if (ticket !== saveNoteRequest) return
    const code = workspaceErrorText(error)
    saveNoteError.value = describeQuestionError(error, 'save')
    if (code.includes('QUESTION_SAVE_EXPIRED')) saveNoteExpired.value = true
  } finally {
    if (ticket === saveNoteRequest) saveNoteBusy.value = false
  }
}

function sourceFor(id: string): QuestionSource | undefined {
  return result.value?.sources.find((source) => source.id === id)
}

function citationLabel(id: string): string {
  const source = sourceFor(id)
  if (!source) return '引用不可用'
  return `[${id}] ${source.title || '未命名条目'} · ${recordedDay(source)}`
}

function recordedDay(source: QuestionSource): string {
  return new Date(source.recorded_at).toLocaleDateString('zh-CN')
}

function citationTitle(id: string): string {
  const source = sourceFor(id)
  return source?.excerpt || '引用不可用'
}

function openSource(source: QuestionSource): void {
  dialog.value?.close()
  emit('open-source', { entry_id: source.entry_id, version: source.version })
}

function openSourceById(id: string): void {
  const source = sourceFor(id)
  if (source) openSource(source)
}

function clearInputs(): void {
  previewRequest += 1
  generateRequest += 1
  question.value = ''
  keywords.value = ''
  includePrivate.value = false
  questionError.value = ''
  previewError.value = ''
  generateError.value = ''
  previewLoading.value = false
  generating.value = false
  discardPreview()
  result.value = null
  selectedIds.value = []
  resetSaveNote()
}

function closeDialog(): void {
  dialog.value?.close()
}

function discardPreview(): void {
  const ticket = preview.value?.preview_id
  preview.value = null
  if (ticket) void questionCancel(ticket).catch(() => undefined)
}

watch([question, keywords, includePrivate, profileId, redact], () => {
  questionError.value = ''
  if (
    !preview.value &&
    !result.value &&
    !previewError.value &&
    !generateError.value &&
    !previewLoading.value
  ) {
    return
  }
  previewRequest += 1
  generateRequest += 1
  previewLoading.value = false
  discardPreview()
  result.value = null
  selectedIds.value = []
  previewError.value = ''
  generateError.value = ''
  resetSaveNote()
})

onMounted(() => {
  showPage(dialog.value)
  void nextTick(() => questionInput.value?.focus())
  void loadStatus()
})

onBeforeUnmount(() => {
  discardPreview()
  resetSaveNote()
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
      class="confirmation-dialog questions-dialog"
      aria-labelledby="questions-dialog-title"
      @close="emit('close')"
    >
      <header class="dialog__header">
        <h2 id="questions-dialog-title">问答</h2>
        <button class="button switch-assistant" :disabled="busy" @click="emit('chat')">返回 AI 助手</button>
        <button type="button" class="button" :disabled="generating" @click="closeDialog">
          关闭
        </button>
      </header>

      <div class="questions-body">
        <form class="questions-ask" aria-label="查找本机资料" @submit.prevent="findSources">
          <label class="questions-field" for="questions-question">
            <span>问题</span>
            <textarea
              id="questions-question"
              ref="questionInput"
              v-model="question"
              rows="3"
              maxlength="500"
              autocomplete="off"
              placeholder="例如：我去年关于旅行的想法有哪些变化？"
              :disabled="generating"
              :aria-invalid="questionError ? 'true' : undefined"
              :aria-describedby="questionError ? 'questions-question-error' : 'questions-question-hint'"
            ></textarea>
          </label>
          <p id="questions-question-hint" class="questions-hint">
            1–500 字（{{ questionLength }}/{{ QUESTION_LIMIT }}）。查找资料只在本机检索，不会发送任何内容。
          </p>
          <label class="questions-field" for="questions-keywords">
            <span>关键词（可选）</span>
            <input
              id="questions-keywords"
              v-model="keywords"
              type="text"
              maxlength="128"
              autocomplete="off"
              placeholder="用空格分隔，仅用于本机检索"
              :disabled="generating"
            />
          </label>
          <p class="questions-hint">{{ keywordLength }}/{{ KEYWORD_LIMIT }} · 关键词只影响本机候选资料。</p>
          <label><input v-model="includePrivate" type="checkbox" :disabled="generating" /> 在本次问答中查找私人资料</label>
          <ModelPicker v-model="profileId" task="question" :disabled="busy" />
          <RedactionToggle v-model="redact" :disabled="busy" />
          <p v-if="questionError" id="questions-question-error" class="questions-error-text" role="alert">
            {{ questionError }}
          </p>
          <div class="questions-actions">
            <button type="submit" class="button button--primary" :disabled="previewLoading || generating">
              {{ previewLoading ? '正在查找…' : '查找资料' }}
            </button>
            <button
              type="button"
              class="button"
              :disabled="previewLoading || generating"
              @click="clearInputs"
            >
              清空
            </button>
          </div>
        </form>

        <section class="questions-budget" aria-labelledby="questions-budget-title">
          <h3 id="questions-budget-title">云端预算</h3>
          <p class="questions-hint">与摘要共享同一个云端美元账本，每个自然月单独设定。</p>

          <p v-if="statusLoading" class="questions-status" role="status">正在读取美元额度状态…</p>
          <div v-else-if="statusError" class="questions-error" role="alert">
            <p>{{ statusError }}</p>
            <button type="button" class="button" :disabled="busy" @click="loadStatus">重试读取状态</button>
          </div>

          <dl v-if="usage" class="questions-usage" aria-label="当月美元额度">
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

          <form class="questions-budget-form" @submit.prevent="saveBudget">
            <label for="questions-monthly-limit">月度美元预算</label>
            <div class="questions-budget-row">
              <input
                id="questions-monthly-limit"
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
            <p class="questions-hint">0 到 10,000 美元，最多两位小数，默认为零美元。</p>
            <p v-if="budgetPending" class="questions-hint" role="status">请保存调整后的预算。</p>
            <p v-if="limitError" class="questions-error-text" role="alert">{{ limitError }}</p>
            <p v-if="budgetError" class="questions-error-text" role="alert">{{ budgetError }}</p>
            <p v-if="budgetNotice" class="questions-notice" role="status">{{ budgetNotice }}</p>
          </form>
        </section>

        <section v-if="!result" class="questions-preview" aria-labelledby="questions-preview-title">
          <h3 id="questions-preview-title">发送预览</h3>

          <p v-if="previewLoading" class="questions-status" role="status">正在本机查找候选资料…</p>
          <div v-else-if="previewError" class="questions-error" role="alert">
            <p>{{ previewError }}</p>
            <button type="button" class="button" :disabled="busy" @click="findSources">重新查找资料</button>
          </div>
          <template v-else-if="preview">
            <dl class="questions-facts">
              <div>
                <dt>服务</dt>
                <dd>{{ preview.provider || '未配置' }}</dd>
              </div>
              <div>
                <dt>模型</dt>
                <dd>{{ preview.model || '未提供' }}</dd>
              </div>
              <div>
                <dt>目标域名</dt>
                <dd>{{ endpointHost(preview.endpoint) || '未提供' }}</dd>
              </div>
              <div>
                <dt>收费预留上限</dt>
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
            <p v-if="preview.endpoint" class="questions-hint">发送地址：{{ preview.endpoint }}</p>

            <p v-if="!preview.usage" class="questions-warning" role="alert">
              暂时无法读取云端预算。仍可在本机查看候选原文，预算恢复后请重新查找资料再发送。
            </p>
            <p v-else-if="!preview.configured" class="questions-warning" role="note">
              所选模型配置不可用。可继续在本机查看候选资料，但无法发送。
            </p>
            <p v-else-if="!preview.preview_id" class="questions-warning" role="note">
              本机候选尚未形成可发送预览，请调整问题后重新查找资料。
            </p>
            <p v-if="budgetShort" class="questions-warning" role="alert">
              可用额度不足，请在「文件 → 模型设置 → 预算与费用」核对每日和本月限额，然后重新查找资料。
            </p>

            <div class="questions-send">
              <p class="questions-label">将发送的问题</p>
              <p class="questions-question">{{ preview.question }}</p>
              <p class="questions-hint">
                仅会发送下面勾选的原文片段；未勾选的资料不会进入本次请求。
              </p>
            </div>

            <div v-if="preview.sources.length" class="questions-sources">
              <p class="questions-label">候选原文（默认全部选中）</p>
              <ul class="questions-source-list">
                <li v-for="source in preview.sources" :key="source.id">
                  <label class="questions-source">
                    <input
                      v-model="selectedIds"
                      type="checkbox"
                      :value="source.id"
                      :disabled="generating"
                    />
                    <span class="questions-source__body">
                      <span class="questions-source__title">
                        {{ source.title || '未命名条目' }}
                        <span v-if="source.private"> · 私人</span>
                        <span class="questions-source__version">v{{ source.version }} · 记录于 {{ recordedDay(source) }}</span>
                      </span>
                      <span class="questions-source__excerpt">{{ source.excerpt || '（空片段）' }}</span>
                      <span class="questions-source__range">
                        第 {{ source.start + 1 }}–{{ source.end }} 个字符
                      </span>
                    </span>
                  </label>
                </li>
              </ul>
            </div>
            <p v-else class="questions-empty">没有找到可供引用的资料。</p>
            <p v-if="preview.sources.length && selectedCount === 0" class="questions-warning" role="alert">
              请至少勾选一条原文片段。
            </p>
          </template>
          <div v-else class="questions-empty">
            <p class="questions-hint">输入问题后点击「查找资料」，先在本机查看候选原文与发送内容。</p>
          </div>
        </section>

        <div v-if="generateError" class="questions-error" role="alert">
          <p>{{ generateError }}</p>
          <button type="button" class="button" :disabled="busy" @click="findSources">重新查找资料</button>
        </div>

        <section v-if="result" class="questions-result" aria-live="polite">
          <h3>回答</h3>
          <p v-if="result.insufficient" class="questions-warning" role="status">
            依据不足：现有资料无法支持可靠回答，未生成段落。
          </p>
          <template v-else>
            <article
              v-for="(paragraph, index) in result.paragraphs"
              :key="index"
              class="questions-paragraph-block"
            >
              <p class="questions-paragraph">{{ paragraph.text }}</p>
              <div v-if="paragraph.source_ids.length" class="questions-citations" aria-label="引用来源">
                <button
                  v-for="sourceId in paragraph.source_ids"
                  :key="sourceId"
                  type="button"
                  class="button questions-citation"
                  :disabled="!sourceFor(sourceId)"
                  :title="citationTitle(sourceId)"
                  @click="openSourceById(sourceId)"
                >
                  {{ citationLabel(sourceId) }}
                </button>
              </div>
            </article>
          </template>
          <p v-if="!result.insufficient && result.sources.length" class="questions-hint">
            点击引用可打开对应条目；原文改版时会提示当前显示最新版本。
          </p>
          <p class="questions-hint">
            本次实际结算后可用：{{ formatUsd(result.usage.available) }}。回答只显示在当前对话框，不会自动保存。
          </p>
          <div class="questions-actions">
            <button type="button" class="button" :disabled="busy" @click="findSources">
              重新查找资料
            </button>
            <button
              v-if="!result.insufficient && result.save_id"
              type="button"
              class="button"
              :disabled="!canSaveNote"
              :aria-busy="saveNoteBusy"
              @click="saveNote"
            >
              {{ savedNote
                ? '已保存为私人笔记'
                : saveNoteBusy
                  ? '正在保存…'
                  : '保存为私人笔记' }}
            </button>
          </div>
          <p v-if="!result.insufficient && result.save_id && !savedNote && !saveNoteExpired" class="questions-hint">
            可在回答生成后 30 分钟内保存。笔记会关联本次发送的全部来源并继承隐私限制。保存不会再次调用模型。
          </p>
          <p v-if="savedNote" class="questions-notice" role="status">
            已保存为私人笔记「{{ savedNote.title }}」。
            <button
              type="button"
              class="button"
              @click="emit('open-source', { entry_id: savedNote.id, version: savedNote.version })"
            >打开笔记</button>
          </p>
          <p v-if="saveNoteError" class="questions-error-text" role="alert">{{ saveNoteError }}</p>
        </section>
      </div>

      <footer v-if="!result" class="questions-footer">
        <p class="questions-hint">确认后才会把上面的问题与勾选片段发送给所示服务商。</p>
        <button
          type="button"
          class="button button--primary"
          :disabled="!canSend"
          :aria-busy="generating"
          @click="send"
        >
          {{ generating ? '正在生成…' : '确认并发送' }}
        </button>
      </footer>
    </dialog>
  </Teleport>
</template>

<style scoped>
.confirmation-dialog.questions-dialog {
  width: min(820px, calc(100vw - 2rem));
  max-height: calc(100dvh - 2rem);
}
.confirmation-dialog.questions-dialog[open] {
  display: flex;
  flex-direction: column;
}
.questions-dialog .dialog__header,
.questions-footer { flex: none; }
.questions-body {
  flex: 1;
  min-height: 0;
  overflow: auto;
  padding: 12px 16px;
  scrollbar-gutter: stable;
}
.questions-ask {
  margin: 0 0 14px;
  padding-bottom: 14px;
  border-bottom: 1px solid var(--line);
}
.questions-field { display: grid; gap: 4px; margin-top: 8px; }
.questions-field span { color: var(--muted); font-size: 13px; }
.questions-field textarea,
.questions-field input {
  width: 100%;
  min-width: 0;
  padding: 6px 8px;
  border: 1px solid var(--border);
  border-radius: 4px;
  background: var(--surface);
  color: var(--text);
  font: inherit;
  font-size: 13px;
  line-height: 1.5;
  resize: vertical;
}
.questions-field textarea { min-height: 4.2rem; max-height: 12rem; }
.questions-field textarea[aria-invalid="true"] { border-color: var(--error); }
.questions-actions {
  display: flex;
  flex-wrap: wrap;
  gap: 8px;
  margin-top: 8px;
}
.questions-hint {
  margin: 5px 0 0;
  color: var(--muted);
  font-size: 12px;
  line-height: 1.5;
  overflow-wrap: anywhere;
}
.questions-status { margin: 8px 0 0; color: var(--muted); font-size: 13px; }
.questions-error {
  margin: 8px 0 12px;
  padding: 8px 10px;
  border: 1px solid var(--error-line);
  border-radius: 4px;
  background: var(--error-bg);
}
.questions-error p { margin: 0 0 7px; overflow-wrap: anywhere; }
.questions-error p:last-child { margin-bottom: 0; }
.questions-error-text { margin: 6px 0 0; color: var(--error); font-size: 13px; }
.questions-notice { margin: 6px 0 0; color: var(--accent); font-size: 13px; }
.questions-warning {
  margin: 8px 0 0;
  color: var(--warning);
  font-size: 13px;
  overflow-wrap: anywhere;
}
.questions-budget {
  margin: 0 0 14px;
  padding-bottom: 14px;
  border-bottom: 1px solid var(--line);
}
.questions-budget h3,
.questions-preview h3,
.questions-result h3 {
  margin: 0 0 8px;
  font-size: 14px;
  font-weight: 650;
}
.questions-usage,
.questions-facts {
  display: grid;
  grid-template-columns: repeat(auto-fit, minmax(7.2rem, 1fr));
  gap: 6px;
  margin: 8px 0 10px;
}
.questions-usage > div,
.questions-facts > div {
  padding: 6px 8px;
  border: 1px solid var(--line);
  border-radius: 4px;
  background: var(--sidebar);
  min-width: 0;
}
.questions-usage dt,
.questions-facts dt { color: var(--muted); font-size: 12px; }
.questions-usage dd,
.questions-facts dd {
  margin: 2px 0 0;
  font-variant-numeric: tabular-nums;
  overflow-wrap: anywhere;
}
.questions-budget-form { margin-top: 8px; }
.questions-budget-form > label { display: block; margin-bottom: 5px; color: var(--muted); font-size: 13px; }
.questions-budget-row { display: flex; flex-wrap: wrap; gap: 8px; }
.questions-budget-row input {
  flex: 1 1 10rem;
  min-width: 0;
  min-height: 32px;
  padding: 3px 7px;
  border: 1px solid var(--border);
  border-radius: 4px;
  background: var(--surface);
}
.questions-budget-row input[aria-invalid="true"] { border-color: var(--error); }
.questions-send,
.questions-sources { margin-top: 10px; }
.questions-label { margin: 0 0 4px; color: var(--muted); font-size: 12px; }
.questions-question {
  margin: 0;
  padding: 8px 10px;
  border: 1px solid var(--line);
  border-radius: 4px;
  background: var(--sidebar);
  font-size: 13px;
  line-height: 1.6;
  white-space: pre-wrap;
  overflow-wrap: anywhere;
}
.questions-source-list {
  margin: 0;
  padding: 0;
  list-style: none;
  border: 1px solid var(--line);
  border-radius: 4px;
  background: var(--surface);
}
.questions-source-list li + li { border-top: 1px solid var(--line); }
.questions-source {
  display: flex;
  gap: 8px;
  align-items: flex-start;
  padding: 8px 10px;
  cursor: pointer;
}
.questions-source input { margin-top: 3px; flex: none; }
.questions-source__body { display: grid; gap: 2px; min-width: 0; }
.questions-source__title { font-size: 13px; font-weight: 600; overflow-wrap: anywhere; }
.questions-source__version { color: var(--muted); font-weight: 400; font-size: 12px; }
.questions-source__excerpt {
  padding: 5px 7px;
  border: 1px solid var(--line);
  border-radius: 3px;
  background: var(--chrome);
  font-size: 12px;
  line-height: 1.55;
  white-space: pre-wrap;
  overflow-wrap: anywhere;
  max-height: 7.5rem;
  overflow: auto;
}
.questions-source__range { color: var(--muted); font-size: 12px; }
.questions-empty { margin: 8px 0 0; }
.questions-empty .questions-hint { margin: 0; }
.questions-result {
  margin-top: 14px;
  padding-top: 12px;
  border-top: 1px solid var(--line);
}
.questions-paragraph-block + .questions-paragraph-block { margin-top: 10px; }
.questions-paragraph {
  margin: 0;
  padding: 8px 10px;
  border: 1px solid var(--line);
  border-radius: 4px;
  background: var(--sidebar);
  font-size: 13px;
  line-height: 1.65;
  white-space: pre-wrap;
  overflow-wrap: anywhere;
}
.questions-citations { display: flex; flex-wrap: wrap; gap: 6px; margin-top: 6px; }
.questions-citation {
  max-width: 100%;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
  color: var(--accent);
}
.questions-footer {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  justify-content: flex-end;
  gap: 8px 12px;
  padding: 10px 16px 12px;
  border-top: 1px solid var(--line);
}
.questions-footer .questions-hint { flex: 1 1 14rem; margin: 0; }
@media (max-width: 600px) {
  .confirmation-dialog.questions-dialog {
    width: calc(100vw - 1rem);
    max-height: calc(100dvh - 1rem);
  }
  .questions-body { padding: 10px 12px; }
  .questions-footer { padding: 9px 12px 10px; }
  .questions-usage,
  .questions-facts { grid-template-columns: repeat(2, minmax(0, 1fr)); }
}
</style>
