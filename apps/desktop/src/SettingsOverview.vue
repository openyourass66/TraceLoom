<script setup lang="ts">
import { computed, onMounted, ref } from 'vue'
import {
  backupSchedule,
  getCloudAudit,
  getModelSettings,
  summaryStatus,
  workspaceIsEncrypted,
  type BackupScheduleStatus,
  type CloudAuditRecord,
  type ModelSettings,
  type SummaryUsage,
} from './workspace'

const loading = ref(true)
const error = ref('')
const settings = ref<ModelSettings | null>(null)
const usage = ref<SummaryUsage | null>(null)
const schedule = ref<BackupScheduleStatus | null>(null)
const encrypted = ref(false)
const lastFailure = ref<CloudAuditRecord | null>(null)

const modelName = (task: string): string => {
  const id = settings.value?.assignments?.[task as keyof ModelSettings['assignments']]
  // Without an explicit assignment the backend falls back to the CC Switch
  // configuration, so "not configured here" does not mean "unavailable".
  if (!id) return '跟随 CC Switch 兼容配置'
  const profile = settings.value?.profiles.find(item => item.id === id)
  return profile ? `${profile.name} · ${profile.model}` : '跟随 CC Switch 兼容配置'
}

const money = (value: number | null | undefined): string => {
  const amount = (value ?? 0) / 1_000_000
  if (amount === 0) return '¥0.00'
  if (amount < 0.01) {
    return `¥${amount.toFixed(4).replace(/0+$/, '').replace(/\.$/, '')}`
  }
  return `¥${amount.toFixed(2)}`
}

const monthly = computed(() => {
  if (!usage.value) return null
  const { spent, monthly_limit: limit, available } = usage.value
  return {
    spent: money(spent),
    limit: money(limit),
    available: money(available),
    daily: usage.value.daily_limit ? `${money(usage.value.daily_spent)} / ${money(usage.value.daily_limit)}` : null,
  }
})

const backupLine = computed(() => {
  if (encrypted.value) return '加密资料库已启用，自动备份保持关闭'
  const status = schedule.value
  if (!status || !status.enabled) return '自动备份未启用'
  const last = status.last_path ? status.last_path.split(/[\\/]/).pop() : '尚未生成'
  return status.last_error ? `上次失败：${status.last_error}` : `已启用，最近文件 ${last}`
})

const failureLine = computed(() => {
  const record = lastFailure.value
  if (!record) return '近期没有失败的云端请求'
  return `${record.workflow} · ${record.status === 'rejected' ? '已拒绝' : '结果未知'}`
})

onMounted(async () => {
  try {
    const [modelResult, usageResult, scheduleResult, encryptedResult, audit] = await Promise.all([
      getModelSettings(),
      summaryStatus('deepseek').catch(() => null),
      backupSchedule('status').catch(() => null),
      workspaceIsEncrypted().catch(() => false),
      getCloudAudit(0).catch(() => null),
    ])
    settings.value = modelResult
    usage.value = usageResult
    schedule.value = scheduleResult
    encrypted.value = encryptedResult === true
    lastFailure.value = audit?.records.find(item => item.status === 'rejected' || item.status === 'uncertain') ?? null
  } catch (cause) {
    error.value = cause instanceof Error ? cause.message : String(cause)
  } finally {
    loading.value = false
  }
})
</script>

<template>
  <section class="settings-overview" aria-labelledby="settings-overview-title">
    <h3 id="settings-overview-title">当前状态</h3>
    <p v-if="error" class="settings-overview__error" role="alert">状态读取失败：{{ error }}</p>
    <p v-else-if="loading" class="settings-overview__loading" role="status">正在读取模型、预算和备份状态…</p>
    <dl v-else class="settings-overview__grid">
      <div><dt>AI 助手</dt><dd>{{ modelName('question') }}</dd></div>
      <div><dt>时段分析</dt><dd>{{ modelName('analysis') }}</dd></div>
      <div>
        <dt>本月预算</dt>
        <dd v-if="monthly">{{ monthly.spent }} / {{ monthly.limit }}<small>剩余 {{ monthly.available }}</small></dd>
        <dd v-else>未建立费用账本</dd>
      </div>
      <div>
        <dt>今日预算</dt>
        <dd v-if="monthly?.daily">{{ monthly.daily }}</dd>
        <dd v-else>未设置每日限额</dd>
      </div>
      <div><dt>备份</dt><dd>{{ backupLine }}</dd></div>
      <div><dt>最近失败</dt><dd>{{ failureLine }}</dd></div>
    </dl>
  </section>
</template>

<style scoped>
.settings-overview { margin-bottom: 22px; padding-bottom: 18px; border-bottom: 1px solid var(--line); }
.settings-overview h3 { margin: 0 0 10px; font-size: 14px; }
.settings-overview__grid {
  display: grid;
  margin: 0;
  gap: 10px 18px;
  grid-template-columns: repeat(auto-fit, minmax(210px, 1fr));
}
.settings-overview__grid div { min-width: 0; }
.settings-overview dt { color: var(--faint); font-size: 11px; letter-spacing: .06em; }
.settings-overview dd { margin: 2px 0 0; font-size: 12px; overflow-wrap: anywhere; }
.settings-overview dd small { display: block; color: var(--muted); font-size: 11px; }
.settings-overview__loading,
.settings-overview__error { margin: 0; color: var(--muted); font-size: 11px; }
.settings-overview__error { color: var(--warm); }
</style>
