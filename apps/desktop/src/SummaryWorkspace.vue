<script setup lang="ts">
import { computed, nextTick, onBeforeUnmount, onMounted, ref, watch } from 'vue'
import ModelPicker from './ModelPicker.vue'
import RedactionToggle from './RedactionToggle.vue'
import {
  summaryBudget,
  summaryCancel,
  summaryGenerate,
  summaryPreview,
  summaryStatus,
  workspaceErrorText,
  type SummaryMode,
  type SummaryPreview,
  type SummaryResult,
  type SummaryUsage,
  type PrivacyLevel,
} from './workspace'

const props = defineProps<{ entryId: string; version: number; privacyLevel: PrivacyLevel }>()
const emit = defineEmits<{ close: []; 'use-draft': [result: SummaryResult] }>()

const POINT_LIMIT = 1_000_000
const USD_MICRO_UNIT = 1_000_000
const USD_CENTS_IN_MICROS = 10_000
const USD_LIMIT_MICROS = 10_000_000_000
const USD_LIMIT = USD_LIMIT_MICROS / USD_MICRO_UNIT

const dialog = ref<HTMLDialogElement | null>(null)
const closeButton = ref<HTMLButtonElement | null>(null)
const mode = ref<SummaryMode>(props.privacyLevel === 'local_only' ? 'simulation' : 'deepseek')
const profileId = ref('')
const redact = ref(true)
const usage = ref<SummaryUsage | null>(null)
const preview = ref<SummaryPreview | null>(null)
const previewMode = ref<SummaryMode | null>(null)
const result = ref<SummaryResult | null>(null)
const resultMode = ref<SummaryMode | null>(null)
const limitInput = ref<string | number>(mode.value === 'deepseek' ? '0.00' : '0')

const statusLoading = ref(false)
const previewLoading = ref(false)
const budgetSaving = ref(false)
const generating = ref(false)

const statusError = ref('')
const previewError = ref('')
const budgetError = ref('')
const limitError = ref('')
const generateError = ref('')
const budgetNotice = ref('')

let statusRequest = 0
let previewRequest = 0
let budgetRequest = 0
let generateRequest = 0

const isCloud = computed(() => mode.value === 'deepseek')
const cachedText = computed(() => {
  if (!isCloud.value || previewMode.value !== mode.value) return ''
  return preview.value?.cached_text ?? ''
})
const previewTitle = computed(() => preview.value?.outbound?.title ?? preview.value?.source.title ?? '')
const previewExcerpt = computed(() => preview.value?.outbound?.excerpt ?? preview.value?.source.excerpt ?? '')
const busy = computed(() =>
  statusLoading.value || previewLoading.value || budgetSaving.value || generating.value,
)
const pendingLimit = computed(() => parseBudgetInput(limitInput.value, mode.value))
const insufficient = computed(() =>
  Boolean(
    preview.value &&
    previewMode.value === mode.value &&
    usage.value &&
    usage.value.available < preview.value.estimated_points,
  ),
)
const budgetPending = computed(() =>
  Boolean(usage.value) &&
  (pendingLimit.value === null || pendingLimit.value !== usage.value?.monthly_limit),
)
const canGenerate = computed(() =>
  Boolean(preview.value) &&
  previewMode.value === mode.value &&
  !busy.value &&
  !generateError.value &&
  !insufficient.value &&
  !budgetPending.value,
)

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

function formatBudgetInput(value: number, targetMode: SummaryMode): string {
  return targetMode === 'deepseek' ? formatUsdInput(value) : String(value)
}

function parsePointsInput(value: string): number | null {
  const text = value.trim()
  if (!/^\d+$/.test(text)) return null
  const points = Number(text)
  if (!Number.isSafeInteger(points) || points < 0 || points > POINT_LIMIT) return null
  return points
}

function parseUsdInput(value: string): number | null {
  const text = value.trim()
  if (!/^\d+(?:\.\d{1,2})?$/.test(text)) return null
  const [whole, fraction = ''] = text.split('.')
  const cents = Number(whole) * 100 + Number(fraction.padEnd(2, '0').slice(0, 2))
  if (!Number.isSafeInteger(cents) || cents < 0 || cents > USD_LIMIT * 100) return null
  return cents * USD_CENTS_IN_MICROS
}

function parseBudgetInput(value: string | number, targetMode: SummaryMode): number | null {
  const text = String(value)
  return targetMode === 'deepseek' ? parseUsdInput(text) : parsePointsInput(text)
}

function endpointHost(endpoint?: string | null): string {
  if (!endpoint) return ''
  try {
    return new URL(endpoint).host
  } catch {
    return endpoint
  }
}

function describeSummaryError(
  error: unknown,
  stage: 'status' | 'preview' | 'budget' | 'generate',
  targetMode: SummaryMode = mode.value,
): string {
  const cloud = targetMode === 'deepseek'
  const messages: Record<string, string> = {
    SUMMARY_SOURCE_PRIVATE: cloud ? '摘要已拦截私密原文。' : '摘要演练已拦截私密原文。',
    SUMMARY_SOURCE_CHANGED: '原文已更新，请关闭后重新打开条目。',
    SUMMARY_SOURCE_UNAVAILABLE: '原文已不可用，请选择其他条目。',
    SUMMARY_SOURCE_EMPTY: cloud ? '原文开头没有可发送的内容。' : '原文开头没有可供演练的内容。',
    SUMMARY_BUDGET_EXCEEDED: cloud
      ? '可用额度不足，请在「文件 → 模型设置 → 预算与费用」核对每日和本月限额，然后重新预览。'
      : '本月可用演练点不足，请调整额度后重新预览。',
    SUMMARY_BUDGET_INVALID: cloud
      ? '美元预算必须保留两位小数，且不超过 10,000 美元。'
      : '请输入 0 到 1,000,000 之间的整数。',
    SUMMARY_PREVIEW_EXPIRED: '摘要预览已失效，请重新预览。',
    SUMMARY_BUSY: cloud ? '这次云端预览已提交，请刷新用量后重新预览。' : '这次预览已提交，请刷新用量后重新预览。',
    SUMMARY_UNCERTAIN: cloud
      ? '云端请求状态待核对，本次预留继续占用月度美元额度。'
      : '模拟请求状态待核对，本次预留点数继续占用月度额度。',
    SUMMARY_USAGE_UNAVAILABLE: cloud ? '无法读取美元额度账本，请稍后重试。' : '无法读取演练账本，请稍后重试。',
    SUMMARY_CLOUD_CONFIG_UNAVAILABLE: '所选模型配置不可用。请检查模型设置或 CC Switch 后再重新预览。',
    SUMMARY_CLOUD_CONFIG_CHANGED: '所选模型配置已变更，请重新预览并确认。',
    SUMMARY_CLOUD_AUTH: '服务商鉴权失败，请检查模型配置与 API 密钥。',
    SUMMARY_CLOUD_UNAVAILABLE: '暂时无法连接所选服务商，请稍后重新预览。',
    SUMMARY_CLOUD_REJECTED: '服务商拒绝了本次摘要请求，请稍后重新预览。',
    CLOUD_AUDIT_UNAVAILABLE: '无法写入本机发送记录，请检查资料库后重试。',
    SUMMARY_CLOUD_NO_TEXT: '服务商未返回摘要文本；本次实报用量已结算，请重新预览。',
    SUMMARY_FAILED: cloud ? '云端摘要失败，请重新预览。' : '摘要生成失败，请重新预览。',
  }
  const fallback = {
    status: cloud ? '无法读取美元额度状态，请重试。' : '无法读取演练点状态，请重试。',
    preview: cloud ? '无法生成云端摘要预览，请重试。' : '无法生成摘要预览，请重试。',
    budget: cloud ? '无法保存月度美元预算，请重试。' : '无法保存月度演练点，请重试。',
    generate: cloud ? '云端摘要失败，请重新预览。' : '摘要生成失败，请重新预览。',
  }
  return messages[workspaceErrorText(error).trim()] ?? fallback[stage]
}

async function loadStatus(targetMode: SummaryMode = mode.value): Promise<void> {
  const ticket = ++statusRequest
  statusLoading.value = true
  statusError.value = ''
  try {
    const next = await summaryStatus(targetMode)
    if (ticket !== statusRequest || targetMode !== mode.value) return
    if ((next.mode ?? targetMode) !== targetMode) {
      statusError.value = '服务返回的额度模式不一致，请重试。'
      return
    }
    usage.value = next
    limitInput.value = formatBudgetInput(next.monthly_limit, targetMode)
  } catch (error) {
    if (ticket === statusRequest && targetMode === mode.value) {
      statusError.value = describeSummaryError(error, 'status', targetMode)
    }
  } finally {
    if (ticket === statusRequest && targetMode === mode.value) statusLoading.value = false
  }
}

async function requestPreview(targetMode: SummaryMode = mode.value, consent = false): Promise<void> {
  if (previewLoading.value || generating.value) return
  if (targetMode === 'deepseek' && props.privacyLevel === 'private' && !consent) return
  revokePreview()
  const ticket = ++previewRequest
  previewLoading.value = true
  previewError.value = ''
  generateError.value = ''
  budgetNotice.value = ''
  preview.value = null
  previewMode.value = null
  result.value = null
  resultMode.value = null
  try {
    const next = await summaryPreview(props.entryId, props.version, targetMode,
      consent || targetMode === 'simulation', profileId.value || undefined, redact.value)
    if (ticket !== previewRequest || targetMode !== mode.value) {
      void summaryCancel(next.preview_id).catch(() => undefined)
      return
    }
    const responseMode = next.mode ?? targetMode
    if (responseMode !== targetMode) {
      previewError.value = '服务返回的摘要模式不一致，请重试。'
      return
    }
    preview.value = next
    previewMode.value = responseMode
    usage.value = next.usage
    limitInput.value = formatBudgetInput(next.usage.monthly_limit, responseMode)
    statusError.value = ''
  } catch (error) {
    if (ticket === previewRequest && targetMode === mode.value) {
      previewError.value = describeSummaryError(error, 'preview', targetMode)
    }
  } finally {
    if (ticket === previewRequest && targetMode === mode.value) previewLoading.value = false
  }
}

function revokePreview(): void {
  const current = preview.value
  preview.value = null
  previewMode.value = null
  if (current) void summaryCancel(current.preview_id).catch(() => undefined)
}

async function saveBudget(): Promise<void> {
  if (busy.value) return
  const targetMode = mode.value
  const value = parseBudgetInput(limitInput.value, targetMode)
  if (value === null) {
    limitError.value = targetMode === 'deepseek'
      ? '请输入 0 到 10,000 之间的金额，最多两位小数。'
      : '请输入 0 到 1,000,000 之间的整数。'
    return
  }
  limitError.value = ''
  budgetError.value = ''
  budgetNotice.value = ''
  const ticket = ++budgetRequest
  budgetSaving.value = true
  try {
    const next = await summaryBudget(value, targetMode)
    if (ticket !== budgetRequest || targetMode !== mode.value) return
    if ((next.mode ?? targetMode) !== targetMode) {
      budgetError.value = '服务返回的额度模式不一致，请重试。'
      return
    }
    usage.value = next
    limitInput.value = formatBudgetInput(next.monthly_limit, targetMode)
    statusError.value = ''
    budgetNotice.value = targetMode === 'deepseek' ? '已保存本月美元预算。' : '已保存本月额度。'
  } catch (error) {
    if (ticket === budgetRequest && targetMode === mode.value) {
      budgetError.value = describeSummaryError(error, 'budget', targetMode)
    }
  } finally {
    if (ticket === budgetRequest && targetMode === mode.value) budgetSaving.value = false
  }
}

async function generate(): Promise<void> {
  const current = preview.value
  if (
    !current ||
    previewMode.value !== mode.value ||
    busy.value ||
    generateError.value ||
    insufficient.value ||
    budgetPending.value
  ) return
  const targetMode = mode.value
  const previewId = current.preview_id
  const ticket = ++generateRequest
  generating.value = true
  generateError.value = ''
  try {
    const next = await summaryGenerate(previewId)
    if (ticket !== generateRequest || targetMode !== mode.value) return
    const responseMode = next.mode ?? targetMode
    if (responseMode !== targetMode) {
      generateError.value = '服务返回的摘要模式不一致，请重新预览。'
      return
    }
    result.value = next
    resultMode.value = responseMode
    usage.value = next.usage
  } catch (error) {
    if (ticket === generateRequest && targetMode === mode.value) {
      generateError.value = describeSummaryError(error, 'generate', targetMode)
      void loadStatus(targetMode)
    }
  } finally {
    if (ticket === generateRequest && targetMode === mode.value) generating.value = false
  }
}

function selectMode(next: SummaryMode): void {
  if (next === mode.value || busy.value) return
  if (next === 'deepseek' && props.privacyLevel === 'local_only') return
  statusRequest += 1
  previewRequest += 1
  budgetRequest += 1
  generateRequest += 1
  mode.value = next
  usage.value = null
  revokePreview()
  result.value = null
  resultMode.value = null
  statusError.value = ''
  previewError.value = ''
  budgetError.value = ''
  limitError.value = ''
  generateError.value = ''
  budgetNotice.value = ''
  limitInput.value = next === 'deepseek' ? '0.00' : '0'
  void loadStatus(next)
  void requestPreview(next)
}

function useAsDraft(): void {
  const current = result.value
  if (!current || resultMode.value !== mode.value || busy.value) return
  dialog.value?.close()
  emit('use-draft', current)
}

function useCachedAsDraft(): void {
  const current = preview.value
  const text = cachedText.value
  if (!current || !text || previewMode.value !== mode.value || !isCloud.value || busy.value) return
  const draft: SummaryResult = {
    text,
    source: current.source,
    usage: current.usage,
    mode: 'deepseek',
  }
  // Discard the unused preview before opening the local draft.
  revokePreview()
  dialog.value?.close()
  emit('use-draft', draft)
}

function closeDialog(): void {
  dialog.value?.close()
}

watch([profileId, redact], () => {
  // Invalidate an in-flight preview so an older redaction choice cannot land.
  previewRequest += 1
  previewLoading.value = false
  revokePreview()
  result.value = null
  resultMode.value = null
  previewError.value = ''
  generateError.value = ''
  if (isCloud.value) void requestPreview()
})

onMounted(() => {
  dialog.value?.showModal()
  void nextTick(() => closeButton.value?.focus())
  void loadStatus()
  void requestPreview()
})

onBeforeUnmount(() => {
  revokePreview()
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
      class="confirmation-dialog summary-dialog"
      aria-labelledby="summary-dialog-title"
      @close="emit('close')"
    >
      <header class="dialog__header">
        <h2 id="summary-dialog-title">摘要</h2>
        <button ref="closeButton" type="button" class="button" :disabled="generating" @click="closeDialog">
          关闭
        </button>
      </header>

      <div class="summary-body">
        <div class="summary-modes" role="group" aria-label="摘要模式">
          <button
            type="button"
            :aria-pressed="isCloud"
            :disabled="busy || privacyLevel === 'local_only'"
            @click="selectMode('deepseek')"
          >
            云端模型
          </button>
          <button
            type="button"
            :aria-pressed="!isCloud"
            :disabled="busy"
            @click="selectMode('simulation')"
          >
            本地演练
          </button>
        </div>

        <ModelPicker v-if="isCloud" v-model="profileId" task="summary" :disabled="busy" />
        <RedactionToggle v-if="isCloud" v-model="redact" :disabled="busy" />
        <p v-if="isCloud" class="summary-simulation-note summary-cloud-note" role="note">
          <strong>云端摘要</strong> · 仅点击确认后才发送本预览
        </p>
        <p v-else class="summary-simulation-note" role="note">
          <strong>本地模拟</strong> · 实际费用为零
        </p>

        <p v-if="statusLoading" class="summary-status" role="status">
          正在读取{{ isCloud ? '美元额度' : '演练点' }}状态…
        </p>
        <div v-else-if="statusError" class="summary-error" role="alert">
          <p>{{ statusError }}</p>
          <button type="button" class="button" :disabled="busy" @click="loadStatus()">重试读取状态</button>
        </div>

        <dl v-if="usage" class="summary-usage" :aria-label="isCloud ? '当月美元额度' : '当月演练点'">
          <div>
            <dt>当月</dt>
            <dd>{{ usage.month }}</dd>
          </div>
          <div>
            <dt>{{ isCloud ? '已结算' : '已消耗' }}</dt>
            <dd>{{ isCloud ? formatUsd(usage.spent) : formatPoints(usage.spent) }}</dd>
          </div>
          <div>
            <dt>待核对</dt>
            <dd>{{ isCloud ? formatUsd(usage.reserved) : formatPoints(usage.reserved) }}</dd>
          </div>
          <div>
            <dt>可用</dt>
            <dd>{{ isCloud ? formatUsd(usage.available) : formatPoints(usage.available) }}</dd>
          </div>
          <div>
            <dt>{{ isCloud ? '月度预算' : '月度上限' }}</dt>
            <dd>{{ isCloud ? formatUsd(usage.monthly_limit) : formatPoints(usage.monthly_limit) }}</dd>
          </div>
        </dl>

        <form class="summary-budget" @submit.prevent="saveBudget">
          <label for="summary-monthly-limit">{{ isCloud ? '月度美元预算' : '月度演练点上限' }}</label>
          <div class="summary-budget__row">
            <input
              id="summary-monthly-limit"
              v-model="limitInput"
              type="number"
              min="0"
              :max="isCloud ? USD_LIMIT : POINT_LIMIT"
              :step="isCloud ? '0.01' : '1'"
              required
              :inputmode="isCloud ? 'decimal' : 'numeric'"
              :disabled="busy"
              :aria-invalid="limitError ? 'true' : undefined"
              :aria-describedby="limitError ? 'summary-limit-error' : 'summary-limit-hint'"
              @input="limitError = ''"
            />
            <button type="submit" class="button" :disabled="busy">{{ isCloud ? '保存预算' : '保存额度' }}</button>
          </div>
          <p v-if="isCloud" id="summary-limit-hint" class="summary-hint">
            每个自然月单独设定预算，默认为零美元。
          </p>
          <p v-else id="summary-limit-hint" class="summary-hint">
            0 到 1,000,000 的整数，仅约束本地模拟请求。默认额度为零。
          </p>
          <p v-if="budgetPending" class="summary-hint" role="status">
            请保存调整后的{{ isCloud ? '预算' : '额度' }}。
          </p>
          <p v-if="limitError" id="summary-limit-error" class="summary-error-text" role="alert">
            {{ limitError }}
          </p>
          <p v-if="budgetError" class="summary-error-text" role="alert">{{ budgetError }}</p>
          <p v-if="budgetNotice" class="summary-notice" role="status">{{ budgetNotice }}</p>
        </form>

        <section v-if="!result" class="summary-preview" aria-labelledby="summary-preview-title">
          <h3 id="summary-preview-title">发送预览</h3>
          <div v-if="isCloud && privacyLevel === 'private'" class="summary-actions">
            <button v-if="!preview" type="button" class="button" :disabled="busy" @click="requestPreview(mode, true)">授权本次摘要预览</button>
            <button v-else type="button" class="button" :disabled="busy" @click="revokePreview">撤回本次授权</button>
          </div>

          <p v-if="previewLoading" class="summary-status" role="status">
            正在准备{{ isCloud ? '云端' : '' }}摘要预览…
          </p>
          <div v-else-if="previewError" class="summary-error" role="alert">
            <p>{{ previewError }}</p>
            <button type="button" class="button" :disabled="busy" @click="requestPreview()">重新预览</button>
          </div>
          <template v-else-if="preview">
            <dl class="summary-facts">
              <template v-if="isCloud">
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
                  <dt>费用预留上限</dt>
                  <dd>{{ formatUsd(preview.estimated_points) }}</dd>
                </div>
              </template>
              <template v-else>
                <div>
                  <dt>服务</dt>
                  <dd>{{ preview.provider || '本地模拟服务' }}</dd>
                </div>
                <div>
                  <dt>模型</dt>
                  <dd>{{ preview.model || '本地模拟模型' }}</dd>
                </div>
                <div>
                  <dt>上限演练点</dt>
                  <dd>{{ formatPoints(preview.estimated_points) }}</dd>
                </div>
              </template>
            </dl>
            <p v-if="isCloud && preview.endpoint" class="summary-hint">
              发送地址：{{ preview.endpoint }}
            </p>
            <div class="summary-source">
              <p class="summary-source__label">{{ isCloud ? '将发送的标题' : '原文标题' }}</p>
              <p class="summary-source__title">{{ previewTitle || '未命名条目' }}</p>
              <p class="summary-source__label">{{ isCloud ? '将发送的精确片段' : '演练片段' }}</p>
              <pre v-if="previewExcerpt" class="summary-source__excerpt">{{ previewExcerpt }}</pre>
              <p v-else class="summary-hint">{{ isCloud ? '将发送整条原文（未截取片段）。' : '整条原文（未截取片段）。' }}</p>
            </div>
            <p v-if="isCloud && preview.source.start !== null && preview.source.end !== null" class="summary-hint">
              片段范围为第 {{ preview.source.start + 1 }}–{{ preview.source.end }} 个字符。
            </p>
            <div v-if="cachedText" class="summary-cache">
              <p class="summary-source__label">本机缓存摘要</p>
              <pre class="summary-cache__text">{{ cachedText }}</pre>
              <p class="summary-hint">本次未发送请求，也未产生费用。摘要在本机可复用 30 分钟。</p>
              <div class="summary-cache__actions">
                <button type="button" class="button" :disabled="busy" @click="useCachedAsDraft">用缓存摘要创建草稿</button>
              </div>
            </div>
            <p v-if="insufficient" class="summary-warning" role="alert">
              {{ isCloud
                ? cachedText
                  ? '可用额度不足，无法重新发送。你仍可用缓存摘要创建草稿。'
                  : '可用额度不足，请在「文件 → 模型设置 → 预算与费用」核对每日和本月限额，然后重新预览。'
                : '可用演练点不足以覆盖本次上限，请先调整额度。' }}
            </p>
            <p v-if="isCloud" class="summary-consent" role="note">
              <template v-if="cachedText">
                点击下方「确认重新发送并生成」会把本预览中的标题和片段再次发送给所示服务商，并再次计费。
                用上方缓存摘要创建草稿不会发送，也不产生费用。
              </template>
              <template v-else>
                仅点击下方确认按钮，才会把本预览中的标题和片段发送给所示服务商。
              </template>
              账本先按费用上限保守预留，生成后按模型实报用量估算结算；结果不明确时保留待核对。
            </p>
          </template>
          <div v-else class="summary-empty">
            <p class="summary-hint">尚未预览。调整{{ isCloud ? '预算' : '额度' }}后请重新预览。</p>
            <button type="button" class="button" :disabled="busy" @click="requestPreview()">重新预览</button>
          </div>
        </section>

        <div v-if="generateError" class="summary-error" role="alert">
          <p>{{ generateError }}</p>
          <button type="button" class="button" :disabled="busy" @click="requestPreview()">重新预览</button>
        </div>

        <section v-if="result" class="summary-result" aria-live="polite">
          <h3>摘要结果</h3>
          <pre class="summary-result__text">{{ result.text }}</pre>
          <p class="summary-source__label">来源</p>
          <p class="summary-source__title">{{ result.source.title || '未命名条目' }}</p>
          <pre v-if="result.source.excerpt" class="summary-source__excerpt">{{ result.source.excerpt }}</pre>
          <dl v-if="isCloud && result.token_usage" class="summary-facts summary-token-usage">
            <div>
              <dt>输入 token</dt>
              <dd>{{ formatPoints(result.token_usage.input_tokens) }}</dd>
            </div>
            <div>
              <dt>缓存命中 token</dt>
              <dd>{{ formatPoints(result.token_usage.cached_input_tokens) }}</dd>
            </div>
            <div>
              <dt>输出 token</dt>
              <dd>{{ formatPoints(result.token_usage.output_tokens) }}</dd>
            </div>
          </dl>
          <p v-if="isCloud" class="summary-hint">
            本次已按服务商返回的用量估算费用。
          </p>
        </section>
      </div>

      <footer class="summary-actions">
        <div class="summary-actions__buttons">
          <button
            v-if="!result"
            type="button"
            class="button button--primary"
            :disabled="!canGenerate || generating"
            :aria-busy="generating"
            @click="generate"
          >
            {{ generating ? '正在生成…' : isCloud ? (cachedText ? '确认重新发送并生成' : '确认并发送') : '确认生成' }}
          </button>
          <button
            v-else
            type="button"
            class="button button--primary"
            :disabled="busy"
            @click="useAsDraft"
          >
            用作记忆草稿
          </button>
        </div>
      </footer>
    </dialog>
  </Teleport>
</template>

<style scoped>
.confirmation-dialog.summary-dialog {
  width: min(760px, calc(100vw - 2rem));
  max-height: calc(100dvh - 2rem);
}
.confirmation-dialog.summary-dialog[open] {
  display: flex;
  flex-direction: column;
}
.summary-dialog .dialog__header,
.summary-actions { flex: none; }
.summary-body {
  flex: 1;
  min-height: 0;
  overflow: auto;
  padding: 12px 16px;
  scrollbar-gutter: stable;
}
.summary-modes {
  display: flex;
  gap: 4px;
  margin: 0 0 10px;
  border-bottom: 1px solid var(--line);
}
.summary-modes button {
  min-height: 34px;
  padding: 0 10px;
  border: 0;
  border-bottom: 2px solid transparent;
  background: transparent;
  color: var(--muted);
  white-space: nowrap;
}
.summary-modes button:hover:not(:disabled) {
  color: var(--text);
  background: var(--hover);
}
.summary-modes button[aria-pressed="true"] {
  border-bottom-color: var(--accent);
  color: var(--accent);
  font-weight: 600;
}
.summary-modes button:disabled { cursor: default; opacity: .65; }
.summary-simulation-note {
  margin: 0 0 12px;
  padding: 7px 10px;
  border: 1px solid var(--border);
  border-radius: 4px;
  background: var(--active);
  color: var(--accent);
  font-size: 13px;
}
.summary-cloud-note {
  border-color: var(--warning-line);
  background: var(--warning-bg);
  color: var(--warning);
}
.summary-consent {
  margin: 10px 0 0;
  padding: 7px 10px;
  border: 1px solid var(--warning-line);
  border-radius: 4px;
  background: var(--warning-bg);
  color: var(--warning);
  font-size: 12px;
  line-height: 1.6;
}
.summary-token-usage { margin-top: 10px; }
.summary-status { margin: 0 0 10px; color: var(--muted); font-size: 13px; }
.summary-usage {
  display: grid;
  grid-template-columns: repeat(auto-fit, minmax(7.2rem, 1fr));
  gap: 6px;
  margin: 0 0 14px;
}
.summary-usage > div,
.summary-facts > div {
  padding: 6px 8px;
  border: 1px solid var(--line);
  border-radius: 4px;
  background: var(--sidebar);
}
.summary-usage dt,
.summary-facts dt { color: var(--muted); font-size: 12px; }
.summary-usage dd,
.summary-facts dd {
  margin: 2px 0 0;
  font-variant-numeric: tabular-nums;
  overflow-wrap: anywhere;
}
.summary-budget {
  margin: 0 0 14px;
  padding-bottom: 14px;
  border-bottom: 1px solid var(--line);
}
.summary-budget label { display: block; margin-bottom: 5px; color: var(--muted); font-size: 13px; }
.summary-budget__row { display: flex; flex-wrap: wrap; gap: 8px; }
.summary-budget__row input {
  flex: 1 1 10rem;
  min-width: 0;
  min-height: 32px;
  padding: 3px 7px;
  border: 1px solid var(--border);
  border-radius: 4px;
  background: var(--surface);
}
.summary-budget__row input[aria-invalid="true"] { border-color: var(--error); }
.summary-hint { margin: 5px 0 0; color: var(--muted); font-size: 12px; overflow-wrap: anywhere; }
.summary-error { margin: 0 0 12px; padding: 8px 10px; border: 1px solid var(--error-line); border-radius: 4px; background: var(--error-bg); }
.summary-error p { margin: 0 0 7px; overflow-wrap: anywhere; }
.summary-error p:last-child { margin-bottom: 0; }
.summary-error-text { margin: 5px 0 0; color: var(--error); font-size: 13px; }
.summary-notice { margin: 5px 0 0; color: var(--accent); font-size: 13px; }
.summary-warning { margin: 8px 0 0; color: var(--warning); font-size: 13px; overflow-wrap: anywhere; }
.summary-empty { display: flex; flex-wrap: wrap; align-items: center; gap: 8px; }
.summary-empty .summary-hint { margin: 0; }
.summary-preview h3,
.summary-result h3 { margin: 0 0 8px; font-size: 14px; font-weight: 650; }
.summary-preview { margin-top: 2px; }
.summary-facts {
  display: grid;
  grid-template-columns: repeat(auto-fit, minmax(8rem, 1fr));
  gap: 5px;
  margin: 0 0 10px;
}
.summary-source { margin-top: 8px; }
.summary-source__label { margin: 0 0 3px; color: var(--muted); font-size: 12px; }
.summary-source__title { margin: 0 0 7px; font-weight: 600; overflow-wrap: anywhere; }
.summary-source__excerpt,
.summary-result__text {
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
.summary-source__excerpt { max-height: 9rem; }
.summary-cache {
  margin-top: 10px;
  padding: 8px 10px;
  border: 1px solid var(--warning-line);
  border-radius: 4px;
  background: var(--warning-bg);
}
.summary-cache__text {
  margin: 0 0 6px;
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
  max-height: 9rem;
}
.summary-cache .summary-hint { margin: 0; }
.summary-cache__actions { display: flex; margin-top: 7px; }
.summary-result { margin-top: 14px; padding-top: 12px; border-top: 1px solid var(--line); }
.summary-result__text { max-height: 16rem; background: var(--sidebar); }
.summary-actions {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  justify-content: flex-end;
  gap: 8px;
  padding: 10px 16px 12px;
  border-top: 1px solid var(--line);
}
.summary-actions__buttons { display: flex; flex-wrap: wrap; gap: 8px; }
@media (max-width: 560px) {
  .confirmation-dialog.summary-dialog {
    width: calc(100vw - 1rem);
    max-height: calc(100dvh - 1rem);
  }
  .summary-body { padding: 10px 12px; }
  .summary-actions { padding-inline: 12px; }
  .summary-actions__buttons { width: 100%; }
  .summary-actions__buttons .button { flex: 1 1 auto; }
}
</style>
