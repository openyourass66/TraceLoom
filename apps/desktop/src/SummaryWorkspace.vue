<script setup lang="ts">
import { computed, nextTick, onBeforeUnmount, onMounted, ref } from 'vue'
import {
  summaryBudget,
  summaryGenerate,
  summaryPreview,
  summaryStatus,
  workspaceErrorText,
  type SummaryPreview,
  type SummaryResult,
  type SummaryUsage,
} from './workspace'

const props = defineProps<{ entryId: string; version: number }>()
const emit = defineEmits<{ close: []; 'use-draft': [result: SummaryResult] }>()

const POINT_LIMIT = 1_000_000

const dialog = ref<HTMLDialogElement | null>(null)
const closeButton = ref<HTMLButtonElement | null>(null)
const usage = ref<SummaryUsage | null>(null)
const preview = ref<SummaryPreview | null>(null)
const result = ref<SummaryResult | null>(null)
const limitInput = ref(0)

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

const busy = computed(() =>
  statusLoading.value || previewLoading.value || budgetSaving.value || generating.value,
)
const insufficient = computed(() =>
  Boolean(
    preview.value &&
    usage.value &&
    usage.value.available < preview.value.estimated_points,
  ),
)
const budgetPending = computed(() =>
  Boolean(usage.value) && Number(limitInput.value) !== usage.value?.monthly_limit,
)
const canGenerate = computed(() =>
  Boolean(preview.value) && !busy.value && !generateError.value &&
  !insufficient.value && !budgetPending.value,
)

function formatPoints(value: number): string {
  return new Intl.NumberFormat('zh-CN', { maximumFractionDigits: 0 }).format(value)
}

function describeSummaryError(error: unknown, stage: 'status' | 'preview' | 'budget' | 'generate'): string {
  const messages: Record<string, string> = {
    SUMMARY_SOURCE_PRIVATE: '摘要演练已拦截私密原文。',
    SUMMARY_SOURCE_CHANGED: '原文已更新，请关闭后重新打开条目。',
    SUMMARY_SOURCE_UNAVAILABLE: '原文已不可用，请选择其他条目。',
    SUMMARY_SOURCE_EMPTY: '原文开头没有可供演练的内容。',
    SUMMARY_BUDGET_EXCEEDED: '本月可用演练点不足，请调整额度后重新预览。',
    SUMMARY_PREVIEW_EXPIRED: '摘要预览已失效，请重新预览。',
    SUMMARY_BUSY: '这次预览已提交，请刷新用量后重新预览。',
    SUMMARY_UNCERTAIN: '模拟请求状态待核对，本次预留点数继续占用月度额度。',
    SUMMARY_USAGE_UNAVAILABLE: '无法读取演练账本，请稍后重试。',
  }
  const fallback = {
    status: '无法读取演练点状态，请重试。',
    preview: '无法生成摘要预览，请重试。',
    budget: '无法保存月度演练点，请重试。',
    generate: '摘要生成失败，请重新预览。',
  }
  return messages[workspaceErrorText(error).trim()] ?? fallback[stage]
}

async function loadStatus(): Promise<void> {
  const ticket = ++statusRequest
  statusLoading.value = true
  statusError.value = ''
  try {
    const next = await summaryStatus()
    if (ticket !== statusRequest) return
    usage.value = next
    limitInput.value = next.monthly_limit
  } catch (error) {
    if (ticket === statusRequest) {
      statusError.value = describeSummaryError(error, 'status')
    }
  } finally {
    if (ticket === statusRequest) statusLoading.value = false
  }
}

async function requestPreview(): Promise<void> {
  if (previewLoading.value || generating.value) return
  const ticket = ++previewRequest
  previewLoading.value = true
  previewError.value = ''
  generateError.value = ''
  budgetNotice.value = ''
  preview.value = null
  result.value = null
  try {
    const next = await summaryPreview(props.entryId, props.version)
    if (ticket !== previewRequest) return
    preview.value = next
    usage.value = next.usage
    statusError.value = ''
  } catch (error) {
    if (ticket === previewRequest) {
      previewError.value = describeSummaryError(error, 'preview')
    }
  } finally {
    if (ticket === previewRequest) previewLoading.value = false
  }
}

async function saveBudget(): Promise<void> {
  if (busy.value) return
  const value = Number(limitInput.value)
  if (!Number.isInteger(value) || value < 0 || value > POINT_LIMIT) {
    limitError.value = '请输入 0 到 1,000,000 之间的整数。'
    return
  }
  limitError.value = ''
  budgetError.value = ''
  budgetNotice.value = ''
  const ticket = ++budgetRequest
  budgetSaving.value = true
  try {
    const next = await summaryBudget(value)
    if (ticket !== budgetRequest) return
    usage.value = next
    limitInput.value = next.monthly_limit
    statusError.value = ''
    budgetNotice.value = '已保存本月额度。'
  } catch (error) {
    if (ticket === budgetRequest) {
      budgetError.value = describeSummaryError(error, 'budget')
    }
  } finally {
    if (ticket === budgetRequest) budgetSaving.value = false
  }
}

async function generate(): Promise<void> {
  const current = preview.value
  if (!current || busy.value || generateError.value || insufficient.value || budgetPending.value) return
  const ticket = ++generateRequest
  generating.value = true
  generateError.value = ''
  try {
    const next = await summaryGenerate(current.preview_id)
    if (ticket !== generateRequest) return
    result.value = next
    usage.value = next.usage
  } catch (error) {
    if (ticket === generateRequest) {
      generateError.value = describeSummaryError(error, 'generate')
      void loadStatus()
    }
  } finally {
    if (ticket === generateRequest) generating.value = false
  }
}

function useAsDraft(): void {
  const current = result.value
  if (!current || busy.value) return
  dialog.value?.close()
  emit('use-draft', current)
}

function closeDialog(): void {
  dialog.value?.close()
}

onMounted(() => {
  dialog.value?.showModal()
  void nextTick(() => closeButton.value?.focus())
  void loadStatus()
  void requestPreview()
})

onBeforeUnmount(() => {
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
        <h2 id="summary-dialog-title">摘要演练</h2>
        <button ref="closeButton" type="button" class="button" :disabled="generating" @click="closeDialog">
          关闭
        </button>
      </header>

      <div class="summary-body">
        <p class="summary-simulation-note" role="note">
          <strong>本地模拟</strong> · 实际费用为零
        </p>

        <p v-if="statusLoading" class="summary-status" role="status">正在读取演练点状态…</p>
        <div v-else-if="statusError" class="summary-error" role="alert">
          <p>{{ statusError }}</p>
          <button type="button" class="button" :disabled="busy" @click="loadStatus">重试读取状态</button>
        </div>

        <dl v-if="usage" class="summary-usage" aria-label="当月演练点">
          <div>
            <dt>当月</dt>
            <dd>{{ usage.month }}</dd>
          </div>
          <div>
            <dt>已消耗</dt>
            <dd>{{ formatPoints(usage.spent) }}</dd>
          </div>
          <div>
            <dt>待核对</dt>
            <dd>{{ formatPoints(usage.reserved) }}</dd>
          </div>
          <div>
            <dt>可用</dt>
            <dd>{{ formatPoints(usage.available) }}</dd>
          </div>
          <div>
            <dt>月度上限</dt>
            <dd>{{ formatPoints(usage.monthly_limit) }}</dd>
          </div>
        </dl>

        <form class="summary-budget" @submit.prevent="saveBudget">
          <label for="summary-monthly-limit">月度演练点上限</label>
          <div class="summary-budget__row">
            <input
              id="summary-monthly-limit"
              v-model.number="limitInput"
              type="number"
              min="0"
              :max="POINT_LIMIT"
              step="1"
              required
              inputmode="numeric"
              :disabled="busy"
              :aria-invalid="limitError ? 'true' : undefined"
              :aria-describedby="limitError ? 'summary-limit-error' : 'summary-limit-hint'"
              @input="limitError = ''"
            />
            <button type="submit" class="button" :disabled="busy">保存额度</button>
          </div>
          <p id="summary-limit-hint" class="summary-hint">
            0 到 1,000,000 的整数，仅约束本地模拟请求。默认额度为零。
          </p>
          <p v-if="budgetPending" class="summary-hint" role="status">
            请保存调整后的额度。
          </p>
          <p v-if="limitError" id="summary-limit-error" class="summary-error-text" role="alert">
            {{ limitError }}
          </p>
          <p v-if="budgetError" class="summary-error-text" role="alert">{{ budgetError }}</p>
          <p v-if="budgetNotice" class="summary-notice" role="status">{{ budgetNotice }}</p>
        </form>

        <section v-if="!result" class="summary-preview" aria-labelledby="summary-preview-title">
          <h3 id="summary-preview-title">发送预览</h3>

          <p v-if="previewLoading" class="summary-status" role="status">正在准备摘要预览…</p>
          <div v-else-if="previewError" class="summary-error" role="alert">
            <p>{{ previewError }}</p>
            <button type="button" class="button" :disabled="busy" @click="requestPreview">重新预览</button>
          </div>
          <template v-else-if="preview">
            <dl class="summary-facts">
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
            </dl>
            <div class="summary-source">
              <p class="summary-source__label">原文标题</p>
              <p class="summary-source__title">{{ preview.source.title || '未命名条目' }}</p>
              <p class="summary-source__label">将发送的精确片段</p>
              <pre v-if="preview.source.excerpt" class="summary-source__excerpt">{{ preview.source.excerpt }}</pre>
              <p v-else class="summary-hint">将发送整条原文（未截取片段）。</p>
            </div>
            <p v-if="insufficient" class="summary-warning" role="alert">
              可用演练点不足以覆盖本次上限，请先调整额度。
            </p>
          </template>
          <div v-else class="summary-empty">
            <p class="summary-hint">尚未预览。调整额度后请重新预览。</p>
            <button type="button" class="button" :disabled="busy" @click="requestPreview">重新预览</button>
          </div>
        </section>

        <div v-if="generateError" class="summary-error" role="alert">
          <p>{{ generateError }}</p>
          <button type="button" class="button" :disabled="busy" @click="requestPreview">重新预览</button>
        </div>

        <section v-if="result" class="summary-result" aria-live="polite">
          <h3>摘要结果</h3>
          <pre class="summary-result__text">{{ result.text }}</pre>
          <p class="summary-source__label">来源</p>
          <p class="summary-source__title">{{ result.source.title || '未命名条目' }}</p>
          <pre v-if="result.source.excerpt" class="summary-source__excerpt">{{ result.source.excerpt }}</pre>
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
            {{ generating ? '正在生成…' : '确认生成' }}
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
.summary-simulation-note {
  margin: 0 0 12px;
  padding: 7px 10px;
  border: 1px solid #cbd9e8;
  border-radius: 4px;
  background: var(--active);
  color: var(--accent);
  font-size: 13px;
}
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
  border: 1px solid #cbd3df;
  border-radius: 4px;
  background: var(--surface);
}
.summary-budget__row input[aria-invalid="true"] { border-color: var(--error); }
.summary-hint { margin: 5px 0 0; color: var(--muted); font-size: 12px; overflow-wrap: anywhere; }
.summary-error { margin: 0 0 12px; padding: 8px 10px; border: 1px solid #e4bdbd; border-radius: 4px; background: #fff5f5; }
.summary-error p { margin: 0 0 7px; overflow-wrap: anywhere; }
.summary-error p:last-child { margin-bottom: 0; }
.summary-error-text { margin: 5px 0 0; color: var(--error); font-size: 13px; }
.summary-notice { margin: 5px 0 0; color: var(--accent); font-size: 13px; }
.summary-warning { margin: 8px 0 0; color: #71491f; font-size: 13px; overflow-wrap: anywhere; }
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
