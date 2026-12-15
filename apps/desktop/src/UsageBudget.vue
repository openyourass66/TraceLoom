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

const CNY_MICRO_UNIT = 1_000_000
const CNY_CENTS_IN_MICROS = 10_000
const CNY_MAX_CENTS = 1_000_000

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

const monthlyValue = computed(() => parseAmountInput(monthlyInput.value))
const dailyInvalid = computed(() =>
  dailySupported.value &&
  dailyInput.value.trim() !== '' &&
  parseAmountInput(dailyInput.value) === null,
)
const canSave = computed(() =>
  usage.value !== null &&
  !loading.value &&
  !saving.value &&
  monthlyValue.value !== null &&
  !dailyInvalid.value,
)
const monthlyUsed = computed(() => {
  const current = usage.value
  if (!current) return 0
  return current.spent + current.reserved
})
const monthlyAvailable = computed(() => {
  const current = usage.value
  if (!current) return 0
  return Math.max(0, current.monthly_limit - monthlyUsed.value)
})
const monthlyPercent = computed(() => {
  const current = usage.value
  if (!current || current.monthly_limit <= 0) return 0
  return Math.min(100, Math.round((monthlyUsed.value / current.monthly_limit) * 100))
})

function formatCny(value: number): string {
  const amount = value / CNY_MICRO_UNIT
  if (amount === 0) return '¥0.00'
  if (amount > 0 && amount < 0.01) {
    return `¥${amount.toFixed(4).replace(/0+$/, '').replace(/\.$/, '')}`
  }
  return `¥${amount.toFixed(2)}`
}

function formatAmountInput(value: number): string {
  return (value / CNY_MICRO_UNIT).toFixed(2)
}

function parseAmountInput(value: string): number | null {
  const text = value.trim()
  if (!/^\d+(?:\.\d{1,2})?$/.test(text)) return null
  const [whole, fraction = ''] = text.split('.')
  const cents = Number(whole) * 100 + Number(fraction.padEnd(2, '0').slice(0, 2))
  if (!Number.isSafeInteger(cents) || cents < 0 || cents > CNY_MAX_CENTS) return null
  return cents * CNY_CENTS_IN_MICROS
}

function applyUsage(next: SummaryUsage): void {
  usage.value = next
  dailySupported.value = Object.prototype.hasOwnProperty.call(next, 'daily_limit')
  monthlyInput.value = formatAmountInput(next.monthly_limit)
  dailyInput.value = next.daily_limit == null ? '' : formatAmountInput(next.daily_limit)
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
    if (ticket === loadRequest) error.value = '无法读取预算状态，请重试。'
  } finally {
    if (ticket === loadRequest) loading.value = false
  }
}

async function save(): Promise<void> {
  const monthly = monthlyValue.value
  if (monthly === null) {
    error.value = '月度限额必填，请输入 0 到 10,000 元，最多两位小数。'
    return
  }
  let daily: number | null | undefined
  if (dailySupported.value) {
    if (dailyInput.value.trim() === '') {
      daily = null
    } else {
      const parsed = parseAmountInput(dailyInput.value)
      if (parsed === null) {
        error.value = '每日限额请输入 0 到 10,000 元，最多两位小数，或留空取消。'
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
    notice.value = '已保存预算限额。'
  } catch {
    if (ticket === saveRequest) error.value = '无法保存预算限额，请检查金额后重试。'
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
  <section v-if="defaultOpen" class="usage-budget usage-budget--inline" aria-labelledby="usage-budget-heading">
    <div class="usage-budget__head">
      <div>
        <h3 id="usage-budget-heading">预算与费用</h3>
        <small>控制云端模型调用的月度与每日花费上限（人民币）。</small>
      </div>
      <button type="button" class="button" :disabled="loading || saving" @click="refresh">
        {{ loading ? '刷新中…' : '刷新' }}
      </button>
    </div>

    <p v-if="loading && !usage" class="usage-budget__hint" role="status">正在读取预算状态…</p>
    <template v-else-if="!usage">
      <p class="usage-budget__error" role="alert">{{ error || '尚未读取预算状态。' }}</p>
      <div><button type="button" class="button" @click="refresh">重新读取</button></div>
    </template>
    <template v-else>
      <div class="usage-budget__summary">
        <div class="usage-budget__stat">
          <span>本月已用</span>
          <strong>{{ formatCny(monthlyUsed) }} <small>/ {{ formatCny(usage.monthly_limit) }}</small></strong>
        </div>
        <div class="usage-budget__stat">
          <span>本月剩余</span>
          <strong>{{ formatCny(monthlyAvailable) }}</strong>
        </div>
        <div v-if="dailySupported && usage.daily_limit != null" class="usage-budget__stat">
          <span>今日已用</span>
          <strong>{{ formatCny((usage.daily_spent ?? 0) + (usage.daily_reserved ?? 0)) }} <small>/ {{ formatCny(usage.daily_limit) }}</small></strong>
        </div>
      </div>

      <div class="usage-budget__bar" role="progressbar" :aria-valuenow="monthlyPercent" aria-valuemin="0" aria-valuemax="100" aria-label="本月预算使用比例">
        <i :style="{ width: `${monthlyPercent}%` }"></i>
      </div>

      <p v-if="error" class="usage-budget__error" role="alert">{{ error }}</p>
      <p v-if="notice" class="usage-budget__notice" role="status">{{ notice }}</p>

      <form class="usage-budget__form" @submit.prevent="save">
        <label>
          <span>月度限额（元）</span>
          <input
            v-model="monthlyInput"
            type="text"
            maxlength="8"
            inputmode="decimal"
            required
            placeholder="0.00"
            :disabled="saving"
            :aria-invalid="monthlyInput.trim() !== '' && monthlyValue === null ? 'true' : undefined"
          />
        </label>
        <label v-if="dailySupported">
          <span>每日限额（元，选填）</span>
          <input
            v-model="dailyInput"
            type="text"
            maxlength="8"
            inputmode="decimal"
            placeholder="留空不设每日上限"
            :disabled="saving"
            :aria-invalid="dailyInvalid ? 'true' : undefined"
          />
        </label>
        <div class="usage-budget__footer">
          <small>0 到 10,000 元，最多两位小数；设为 0 会暂停付费请求。</small>
          <button type="submit" class="button button--primary" :disabled="!canSave">
            {{ saving ? '保存中…' : '保存限额' }}
          </button>
        </div>
      </form>
    </template>
  </section>

  <details v-else class="usage-budget" @toggle="toggle">
    <summary>预算与费用</summary>
    <div class="usage-budget__body">
      <p v-if="loading && !usage" class="usage-budget__hint" role="status">正在读取预算状态…</p>
      <template v-else-if="!usage">
        <p class="usage-budget__error" role="alert">{{ error || '尚未读取预算状态。' }}</p>
        <button type="button" class="button" @click="refresh">重新读取</button>
      </template>
      <template v-else>
        <div class="usage-budget__summary">
          <div class="usage-budget__stat">
            <span>本月已用</span>
            <strong>{{ formatCny(monthlyUsed) }} <small>/ {{ formatCny(usage.monthly_limit) }}</small></strong>
          </div>
          <div class="usage-budget__stat">
            <span>本月剩余</span>
            <strong>{{ formatCny(monthlyAvailable) }}</strong>
          </div>
        </div>
        <p v-if="error" class="usage-budget__error" role="alert">{{ error }}</p>
        <p v-if="notice" class="usage-budget__notice" role="status">{{ notice }}</p>
        <form class="usage-budget__form" @submit.prevent="save">
          <label>
            <span>月度限额（元）</span>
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
            <span>每日限额（元，选填）</span>
            <input
              v-model="dailyInput"
              type="text"
              maxlength="8"
              inputmode="decimal"
              placeholder="留空不设每日上限"
              :disabled="saving"
              :aria-invalid="dailyInvalid ? 'true' : undefined"
            />
          </label>
          <div class="usage-budget__footer">
            <small>设为 0 会暂停付费请求。</small>
            <button type="submit" class="button button--primary" :disabled="!canSave">保存限额</button>
          </div>
        </form>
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

.usage-budget--inline {
  margin-top: 0;
  border-top: 0;
  padding-top: 0;
  display: grid;
  gap: 14px;
}

.usage-budget > summary {
  cursor: pointer;
  font-weight: 650;
  padding-block: .3rem;
}

.usage-budget__body {
  display: grid;
  gap: 12px;
  padding-top: 8px;
}

.usage-budget__head {
  display: flex;
  align-items: flex-start;
  justify-content: space-between;
  gap: 12px;
}

.usage-budget__head h3 {
  margin: 0;
  font-size: 14px;
  font-weight: 650;
}

.usage-budget__head small {
  display: block;
  margin-top: 3px;
  font-size: 12px;
  color: var(--muted);
}

.usage-budget__summary {
  display: grid;
  grid-template-columns: repeat(auto-fit, minmax(150px, 1fr));
  gap: 12px;
  padding: 12px 14px;
  border-radius: 10px;
  background: color-mix(in srgb, var(--surface) 75%, var(--bg));
}

.usage-budget__stat {
  display: grid;
  gap: 3px;
}

.usage-budget__stat span {
  font-size: 11px;
  color: var(--muted);
}

.usage-budget__stat strong {
  font-size: 16px;
  font-weight: 650;
  font-variant-numeric: tabular-nums;
  color: var(--text);
}

.usage-budget__stat strong small {
  font-size: 12px;
  font-weight: 400;
  color: var(--muted);
}

.usage-budget__bar {
  height: 6px;
  border-radius: 99px;
  background: color-mix(in srgb, var(--line) 80%, transparent);
  overflow: hidden;
}

.usage-budget__bar i {
  display: block;
  height: 100%;
  border-radius: 99px;
  background: var(--accent);
  transition: width 0.2s ease;
}

.usage-budget__form {
  display: grid;
  grid-template-columns: repeat(auto-fit, minmax(180px, 1fr));
  gap: 12px;
}

.usage-budget__form label {
  display: grid;
  gap: 5px;
  min-width: 0;
  font-size: 12px;
  color: var(--muted);
}

.usage-budget__form input {
  width: 100%;
  min-width: 0;
  padding: 7px 10px;
  border: 1px solid var(--line);
  border-radius: 8px;
  background: var(--surface);
  color: var(--text);
  font-variant-numeric: tabular-nums;
}

.usage-budget__form input[aria-invalid="true"] {
  border-color: var(--danger, #c43e3e);
}

.usage-budget__footer {
  grid-column: 1 / -1;
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  justify-content: space-between;
  gap: 10px;
}

.usage-budget__footer small {
  color: var(--muted);
  font-size: 12px;
}

.usage-budget__hint {
  margin: 0;
  color: var(--muted);
  font-size: 12px;
}

.usage-budget__error {
  margin: 0;
  color: var(--danger, #c43e3e);
  font-size: 12px;
}

.usage-budget__notice {
  margin: 0;
  color: var(--accent);
  font-size: 12px;
}
</style>
