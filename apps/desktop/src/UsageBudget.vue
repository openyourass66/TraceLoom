<script setup lang="ts">
import { computed, onBeforeUnmount, onMounted, ref } from 'vue'
import {
  summaryBudget,
  summaryStatus,
  type SummaryUsage,
} from './workspace'

const props = withDefaults(defineProps<{ defaultOpen?: boolean }>(), {
  defaultOpen: false,
})

const USD_MICRO_UNIT = 1_000_000
const USD_CENTS_IN_MICROS = 10_000
const USD_MAX_CENTS = 1_000_000
const TASK_LABELS: Record<string, string> = {
  uncategorized: '未分类',
  summary: '摘要',
  question: '资料库问答',
  chat: '普通对话',
  library_chat: '资料库对话',
  memory_candidate: '待确认记忆',
  organization: '自动整理',
}

const loading = ref(false)
const saving = ref(false)
const usage = ref<SummaryUsage | null>(null)
const monthlyInput = ref('')
const dailyInput = ref('')
const dailySupported = ref(false)
const error = ref('')
const notice = ref('')
let loadRequest = 0
let saveRequest = 0

const monthlyValue = computed(() => parseUsdInput(monthlyInput.value))
const dailyInvalid = computed(() =>
  dailySupported.value &&
  dailyInput.value.trim() !== '' &&
  parseUsdInput(dailyInput.value) === null,
)
const canSave = computed(() =>
  usage.value !== null &&
  !loading.value &&
  !saving.value &&
  monthlyValue.value !== null &&
  !dailyInvalid.value,
)
const dailyAvailable = computed<number | null>(() => {
  const current = usage.value
  if (!current || !dailySupported.value || current.daily_limit == null) return null
  return Math.max(
    0,
    current.daily_limit - (current.daily_spent ?? 0) - (current.daily_reserved ?? 0),
  )
})
const effectiveAvailable = computed(() => {
  const current = usage.value
  if (!current) return 0
  return dailyAvailable.value === null
    ? current.available
    : Math.min(current.available, dailyAvailable.value)
})
const tokensMonth = computed(() =>
  usage.value?.tokens_month ?? null,
)
const tokensDay = computed(() =>
  usage.value?.tokens_day ?? null,
)

function formatUsd(value: number): string {
  return new Intl.NumberFormat('zh-CN', {
    style: 'currency',
    currency: 'USD',
    currencyDisplay: 'narrowSymbol',
    minimumFractionDigits: 2,
    maximumFractionDigits: 6,
  }).format(value / USD_MICRO_UNIT)
}

function formatUsdInput(value: number): string {
  return (value / USD_MICRO_UNIT).toFixed(2)
}

function formatTokens(value: number): string {
  return new Intl.NumberFormat('zh-CN', { maximumFractionDigits: 0 }).format(value)
}

function parseUsdInput(value: string): number | null {
  const text = value.trim()
  if (!/^\d+(?:\.\d{1,2})?$/.test(text)) return null
  const [whole, fraction = ''] = text.split('.')
  const cents = Number(whole) * 100 + Number(fraction.padEnd(2, '0').slice(0, 2))
  if (!Number.isSafeInteger(cents) || cents < 0 || cents > USD_MAX_CENTS) return null
  return cents * USD_CENTS_IN_MICROS
}

function taskLabel(name: string | null): string {
  return name ? TASK_LABELS[name] ?? name : '未分类'
}

function modelLabel(name: string | null): string {
  return name?.trim() && name !== 'uncategorized' ? name : '未分类'
}

function applyUsage(next: SummaryUsage): void {
  usage.value = next
  dailySupported.value = Object.prototype.hasOwnProperty.call(next, 'daily_limit')
  monthlyInput.value = formatUsdInput(next.monthly_limit)
  dailyInput.value = next.daily_limit == null ? '' : formatUsdInput(next.daily_limit)
}

async function refresh(): Promise<void> {
  if (saving.value) return
  const ticket = ++loadRequest
  loading.value = true
  error.value = ''
  notice.value = ''
  try {
    const next = await summaryStatus('deepseek')
    if (ticket !== loadRequest) return
    if ((next.mode ?? 'deepseek') !== 'deepseek') {
      error.value = '服务返回的额度模式不一致，请重试。'
      return
    }
    applyUsage(next)
  } catch {
    if (ticket === loadRequest) error.value = '无法读取美元额度与费用明细，请重试。'
  } finally {
    if (ticket === loadRequest) loading.value = false
  }
}

async function save(): Promise<void> {
  const monthly = monthlyValue.value
  if (monthly === null) {
    error.value = '月度限额必填，请输入 0 到 10,000 美元，最多两位小数。'
    return
  }
  let daily: number | null | undefined
  if (dailySupported.value) {
    if (dailyInput.value.trim() === '') {
      daily = null
    } else {
      const parsed = parseUsdInput(dailyInput.value)
      if (parsed === null) {
        error.value = '每日限额请输入 0 到 10,000 美元，最多两位小数，或留空取消。'
        return
      }
      daily = parsed
    }
  }
  const ticket = ++saveRequest
  saving.value = true
  error.value = ''
  notice.value = ''
  try {
    const next = await summaryBudget(monthly, 'deepseek', daily)
    if (ticket !== saveRequest) return
    if ((next.mode ?? 'deepseek') !== 'deepseek') {
      error.value = '服务返回的额度模式不一致，请刷新后重试。'
      return
    }
    applyUsage(next)
    notice.value = dailySupported.value
      ? '已保存月度与每日美元限额。'
      : '已保存月度美元限额。'
  } catch {
    if (ticket === saveRequest) error.value = '无法保存美元限额，请检查金额后重试。'
  } finally {
    if (ticket === saveRequest) saving.value = false
  }
}

function toggle(event: Event): void {
  const details = event.target as HTMLDetailsElement
  if (details.open && usage.value === null && !loading.value) void refresh()
}

onMounted(() => {
  if (props.defaultOpen && usage.value === null && !loading.value) {
    void refresh()
  }
})

onBeforeUnmount(() => {
  loadRequest += 1
  saveRequest += 1
})
</script>

<template>
  <details class="usage-budget" :open="defaultOpen || undefined" @toggle="toggle">
    <summary>预算与费用</summary>
    <div class="usage-budget__body">
      <p v-if="loading && !usage" class="usage-budget__hint" role="status">
        正在读取美元额度与费用明细…
      </p>
      <template v-else-if="!usage">
        <p class="usage-budget__error" role="alert">
          {{ error || '尚未读取美元额度。' }}
        </p>
        <button type="button" class="button" @click="refresh">重新读取</button>
      </template>
      <template v-else>
        <div class="usage-budget__actions">
          <button type="button" class="button" :disabled="loading || saving" @click="refresh">
            刷新
          </button>
          <small>只读取本机账本，不会发送模型请求。每日按 UTC 自然日计数。</small>
        </div>
        <p v-if="loading" class="usage-budget__hint" role="status">正在刷新…</p>
        <p v-if="error" class="usage-budget__error" role="alert">{{ error }}</p>
        <p v-if="notice" class="usage-budget__notice" role="status">{{ notice }}</p>

        <section aria-labelledby="usage-budget-month">
          <h4 id="usage-budget-month">本月（UTC）</h4>
          <dl class="usage-budget__figures">
            <div><dt>月份</dt><dd>{{ usage.month }}</dd></div>
            <div><dt>已结算</dt><dd>{{ formatUsd(usage.spent) }}</dd></div>
            <div><dt>占用与待核对</dt><dd>{{ formatUsd(usage.reserved) }}</dd></div>
            <div><dt>月度限额</dt><dd>{{ formatUsd(usage.monthly_limit) }}</dd></div>
            <div><dt>月度可用</dt><dd>{{ formatUsd(Math.max(0, usage.monthly_limit - usage.spent - usage.reserved)) }}</dd></div>
            <template v-if="tokensMonth">
              <div><dt>输入 Token</dt><dd>{{ formatTokens(tokensMonth.input_tokens) }}</dd></div>
              <div><dt>输出 Token</dt><dd>{{ formatTokens(tokensMonth.output_tokens) }}</dd></div>
              <div><dt>缓存命中输入</dt><dd>{{ formatTokens(tokensMonth.cached_input_tokens) }}</dd></div>
            </template>
          </dl>
          <p v-if="tokensMonth?.missing" class="usage-budget__hint">
            本月有 {{ tokensMonth.missing }} 条已结算记录缺少 Token 明细，其余记录已正常汇总。
          </p>
        </section>

        <section aria-labelledby="usage-budget-day">
          <h4 id="usage-budget-day">今日（UTC {{ usage.day ?? '日期未提供' }}）</h4>
          <dl v-if="dailySupported" class="usage-budget__figures">
            <div><dt>已结算</dt><dd>{{ formatUsd(usage.daily_spent ?? 0) }}</dd></div>
            <div><dt>占用与待核对</dt><dd>{{ formatUsd(usage.daily_reserved ?? 0) }}</dd></div>
            <div>
              <dt>每日限额</dt>
              <dd>{{ usage.daily_limit == null ? '未设（按月控制）' : formatUsd(usage.daily_limit) }}</dd>
            </div>
            <div>
              <dt>每日可用</dt>
              <dd>{{ dailyAvailable === null ? '按月控制' : formatUsd(dailyAvailable) }}</dd>
            </div>
            <template v-if="tokensDay">
              <div><dt>输入 Token</dt><dd>{{ formatTokens(tokensDay.input_tokens) }}</dd></div>
              <div><dt>输出 Token</dt><dd>{{ formatTokens(tokensDay.output_tokens) }}</dd></div>
              <div><dt>缓存命中输入</dt><dd>{{ formatTokens(tokensDay.cached_input_tokens) }}</dd></div>
            </template>
          </dl>
          <p v-if="!dailySupported" class="usage-budget__hint">
            当前后端未提供每日预算数据，仍只按月度限额控制。
          </p>
          <p v-else-if="tokensDay?.missing" class="usage-budget__hint">
            今日有 {{ tokensDay.missing }} 条已结算记录缺少 Token 明细，其余记录已正常汇总。
          </p>
        </section>

        <p class="usage-budget__effective">
          实际可用：<strong>{{ formatUsd(effectiveAvailable) }}</strong>
          <span>（{{ dailyAvailable === null ? '仅受月度限额限制' : '取日限额与月限额可用额度的较小值' }}）</span>
        </p>

        <section aria-labelledby="usage-budget-tasks">
          <h4 id="usage-budget-tasks">本月按任务</h4>
          <div class="usage-budget__table-wrap">
            <table v-if="usage.by_task?.length">
              <thead><tr><th>任务</th><th>花费</th><th>预留</th></tr></thead>
              <tbody>
                <tr v-for="(item, index) in usage.by_task" :key="`${item.name ?? ''}-${index}`">
                  <td>{{ taskLabel(item.name) }}</td>
                  <td>{{ formatUsd(item.spent) }}</td>
                  <td>{{ formatUsd(item.reserved) }}</td>
                </tr>
              </tbody>
            </table>
            <p v-else class="usage-budget__hint">
              {{ usage.by_task ? '本月暂无费用记录。' : '当前后端未提供任务费用明细。' }}
            </p>
          </div>
        </section>

        <section aria-labelledby="usage-budget-models">
          <h4 id="usage-budget-models">本月按模型</h4>
          <div class="usage-budget__table-wrap">
            <table v-if="usage.by_model?.length">
              <thead><tr><th>模型</th><th>花费</th><th>预留</th></tr></thead>
              <tbody>
                <tr v-for="(item, index) in usage.by_model" :key="`${item.name ?? ''}-${index}`">
                  <td>{{ modelLabel(item.name) }}</td>
                  <td>{{ formatUsd(item.spent) }}</td>
                  <td>{{ formatUsd(item.reserved) }}</td>
                </tr>
              </tbody>
            </table>
            <p v-else class="usage-budget__hint">
              {{ usage.by_model ? '本月暂无费用记录。' : '当前后端未提供模型费用明细。' }}
            </p>
          </div>
          <p v-if="usage.by_task || usage.by_model" class="usage-budget__hint">
            旧记录没有任务或模型信息，统一计入「未分类」。
          </p>
        </section>

        <section aria-labelledby="usage-budget-form-title">
          <h4 id="usage-budget-form-title">美元限额</h4>
          <form class="usage-budget__form" @submit.prevent="save">
            <label>
              月度限额（必填）
              <input
                v-model="monthlyInput"
                type="text"
                maxlength="8"
                inputmode="decimal"
                required
                :disabled="saving"
                :aria-invalid="monthlyInput.trim() !== '' && monthlyValue === null ? 'true' : undefined"
              />
            </label>
            <label v-if="dailySupported">
              每日限额
              <input
                v-model="dailyInput"
                type="text"
                maxlength="8"
                inputmode="decimal"
                placeholder="留空取消每日限额"
                :disabled="saving"
                :aria-invalid="dailyInvalid ? 'true' : undefined"
              />
            </label>
            <p class="usage-budget__hint">
              0 到 10,000 美元，最多两位小数。月度限额必填。每日限额留空会取消日限制，
              保存后持续生效，设为 0 会暂停付费请求。
            </p>
            <div class="usage-budget__actions">
              <button type="submit" class="button button--primary" :disabled="!canSave">
                确认保存
              </button>
              <button type="button" class="button" :disabled="loading || saving" @click="refresh">
                刷新
              </button>
            </div>
          </form>
        </section>
      </template>
    </div>
  </details>
</template>

<style scoped>
.usage-budget {
  margin-top: 1rem;
  border-top: 1px solid var(--line);
  padding-top: .5rem;
  min-width: 0;
}
.usage-budget > summary {
  cursor: pointer;
  font-weight: 650;
  padding-block: .3rem;
}
.usage-budget__body {
  display: grid;
  gap: .75rem;
  min-width: 0;
}
.usage-budget h4 {
  margin: 0 0 .35rem;
  font-size: .95rem;
}
.usage-budget__actions {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: .5rem;
}
.usage-budget__actions small {
  color: var(--muted);
}
.usage-budget__figures {
  display: grid;
  grid-template-columns: repeat(auto-fit, minmax(8.5rem, 1fr));
  gap: .4rem .8rem;
  margin: 0;
}
.usage-budget__figures dt {
  color: var(--muted);
  font-size: .8rem;
}
.usage-budget__figures dd {
  margin: .1rem 0 0;
  font-variant-numeric: tabular-nums;
}
.usage-budget__table-wrap {
  max-width: 100%;
  overflow-x: auto;
}
.usage-budget__table-wrap table {
  width: 100%;
  border-collapse: collapse;
  font-size: .85rem;
}
.usage-budget__table-wrap th,
.usage-budget__table-wrap td {
  padding: .3rem .4rem;
  border-bottom: 1px solid var(--line);
  text-align: left;
  white-space: nowrap;
}
.usage-budget__table-wrap th:nth-child(n + 2),
.usage-budget__table-wrap td:nth-child(n + 2) {
  text-align: right;
  font-variant-numeric: tabular-nums;
}
.usage-budget__effective {
  margin: 0;
}
.usage-budget__effective span {
  color: var(--muted);
  font-size: .85rem;
}
.usage-budget__form {
  display: grid;
  grid-template-columns: repeat(auto-fit, minmax(12rem, 1fr));
  gap: .6rem;
}
.usage-budget__form label {
  display: grid;
  gap: .25rem;
  min-width: 0;
}
.usage-budget__form input {
  width: 100%;
  min-width: 0;
  padding: .3rem .4rem;
  border: 1px solid var(--line);
  border-radius: 4px;
  background: var(--surface);
}
.usage-budget__form input[aria-invalid="true"] {
  border-color: var(--error);
}
.usage-budget__form .usage-budget__hint,
.usage-budget__form .usage-budget__actions {
  grid-column: 1 / -1;
}
.usage-budget__hint {
  margin: 0;
  color: var(--muted);
  font-size: .85rem;
}
.usage-budget__error {
  margin: 0;
  color: var(--error);
}
.usage-budget__notice {
  margin: 0;
}
@media (max-width: 28rem) {
  .usage-budget__figures {
    grid-template-columns: repeat(auto-fit, minmax(7rem, 1fr));
  }
}
</style>
