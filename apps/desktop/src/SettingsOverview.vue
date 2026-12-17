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
import {
  checkAppUpdate,
  describeUpdateError,
  getAutoCheckUpdate,
  openUpdateUrl,
  setAutoCheckUpdate,
  type UpdateCheckResult,
} from './update'

const loading = ref(true)
const error = ref('')
const settings = ref<ModelSettings | null>(null)
const usage = ref<SummaryUsage | null>(null)
const schedule = ref<BackupScheduleStatus | null>(null)
const encrypted = ref(false)
const lastFailure = ref<CloudAuditRecord | null>(null)
const autoCheckUpdate = ref(getAutoCheckUpdate())
const updateChecking = ref(false)
const updateResult = ref<UpdateCheckResult | null>(null)
const updateError = ref('')

function toggleAutoUpdate(): void {
  autoCheckUpdate.value = !autoCheckUpdate.value
  setAutoCheckUpdate(autoCheckUpdate.value)
}

async function runUpdateCheck(): Promise<void> {
  if (updateChecking.value) return
  updateChecking.value = true
  updateError.value = ''
  try {
    updateResult.value = await checkAppUpdate()
  } catch (cause) {
    updateError.value = describeUpdateError(cause)
  } finally {
    updateChecking.value = false
  }
}

async function downloadUpdate(url: string): Promise<void> {
  try {
    await openUpdateUrl(url)
  } catch (cause) {
    updateError.value = describeUpdateError(cause)
  }
}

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
      <div><dt>问答助手</dt><dd>{{ modelName('question') }}</dd></div>
      <div><dt>每周回顾</dt><dd>{{ modelName('analysis') }}</dd></div>
      <div><dt>事件时间线</dt><dd>{{ modelName('timeline') }}</dd></div>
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

    <div class="settings-update">
      <div class="settings-update__row">
        <div>
          <strong>版本更新</strong>
          <small v-if="updateResult && updateResult.has_update" class="settings-update__new">
            发现新版本 v{{ updateResult.latest_version }}（当前 v{{ updateResult.current_version }}）
          </small>
          <small v-else-if="updateResult">
            已是最新版本（v{{ updateResult.current_version }}）
          </small>
          <small v-else>
            公开检查 GitHub Releases 最新版本，不上传任何个人资料
          </small>
        </div>
        <div class="settings-update__actions">
          <label class="settings-update__auto">
            <input type="checkbox" :checked="autoCheckUpdate" @change="toggleAutoUpdate" />
            <span>启动时自动检查</span>
          </label>
          <button type="button" class="button" :disabled="updateChecking" @click="runUpdateCheck">
            {{ updateChecking ? '检查中…' : '检查更新' }}
          </button>
          <button
            v-if="updateResult?.has_update"
            type="button"
            class="button button--primary"
            @click="downloadUpdate(updateResult.download_url || updateResult.release_url)"
          >
            前往下载
          </button>
        </div>
      </div>
      <p v-if="updateError" class="settings-overview__error" role="alert">{{ updateError }}</p>
      <pre v-if="updateResult?.has_update && updateResult.notes" class="settings-update__notes">{{ updateResult.notes }}</pre>
    </div>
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
.settings-update {
  margin-top: 14px;
  padding-top: 14px;
  border-top: 1px solid var(--line);
}
.settings-update__row {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  justify-content: space-between;
  gap: 10px;
}
.settings-update__row strong {
  display: block;
  font-size: 13px;
}
.settings-update__row small {
  display: block;
  margin-top: 2px;
  color: var(--muted);
  font-size: 12px;
}
.settings-update__new {
  color: var(--accent) !important;
  font-weight: 600;
}
.settings-update__actions {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 10px;
}
.settings-update__auto {
  display: inline-flex;
  align-items: center;
  gap: 6px;
  font-size: 12px;
  color: var(--muted);
}
.settings-update__notes {
  margin: 10px 0 0;
  padding: 10px 12px;
  border: 1px solid var(--line);
  border-radius: 8px;
  background: var(--panel);
  color: var(--text);
  font: 12px/1.6 var(--sans, inherit);
  white-space: pre-wrap;
  max-height: 160px;
  overflow: auto;
}
.settings-overview__grid div { min-width: 0; }
.settings-overview dt { color: var(--faint); font-size: 11px; letter-spacing: .06em; }
.settings-overview dd { margin: 2px 0 0; font-size: 12px; overflow-wrap: anywhere; }
.settings-overview dd small { display: block; color: var(--muted); font-size: 11px; }
.settings-overview__loading,
.settings-overview__error { margin: 0; color: var(--muted); font-size: 11px; }
.settings-overview__error { color: var(--warm); }
</style>
