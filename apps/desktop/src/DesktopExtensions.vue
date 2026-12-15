<script setup lang="ts">
import { computed, onMounted, ref } from 'vue'
import { invoke } from '@tauri-apps/api/core'
import { isWorkspaceError, type EntrySummary, type ImportOutcome } from './workspace'

const props = withDefaults(defineProps<{
  page: 'chat_import' | 'offsite' | 'access'
  entries: EntrySummary[]
  embedded?: boolean
}>(), {
  embedded: false,
})
const emit = defineEmits<{ close: []; imported: [] }>()
const dialog = ref<HTMLDialogElement>()
const title = { chat_import: '导入聊天记录', offsite: '异地加密备份', access: '开放接口' }
const format = ref('chatgpt')
const password = ref('')
const confirm = ref('')
const privateAllowed = ref(false)
const busy = ref(false)
const error = ref('')
const message = ref('')
const client = ref('')
const query = ref('')
const selected = ref<string[]>([])
const available = computed(() => props.entries.filter(e => !e.private && !e.deleted_at))
const filtered = computed(() => available.value.filter(e => e.title.includes(query.value.trim())))
const status = ref<{ enabled: boolean; client: string; seconds: number; count: number; calls: number }>()
const grant = ref<{ token: string; base: string }>()

function call<T>(action: string, data?: object) {
  return invoke<T>('workspace_extension', { action, data })
}

async function perform(action: string) {
  if (busy.value) return
  busy.value = true
  error.value = message.value = ''
  try {
    if (action === 'chat_import') {
      const result = await call<ImportOutcome | null>(action, { format: format.value })
      if (!result) return
      if (result.status === 'failed') {
        error.value = result.detail === 'content_too_large' || result.detail === 'file_too_large'
          ? '文件或正文过大，请拆分后重试。' : '无法识别完整记录，请检查格式、编码和消息类型。'
        return
      }
      message.value = result.status === 'imported' ? '已保存为私人笔记并保留原件。'
        : result.status === 'duplicate' ? '相同原件已存在。' : '相同原件在废纸篓中，可手动恢复。'
      emit('imported')
    } else if (action === 'offsite') {
      const result = await call<{ path: string } | null>(action, { password: password.value, include_private: privateAllowed.value })
      if (result) {
        message.value = '已写入并回读验证 ' + result.path
        password.value = confirm.value = ''
      }
    } else {
      if (action === 'grant') {
        const entries = Object.fromEntries(available.value.filter(e => selected.value.includes(e.id)).map(e => [e.id, e.version]))
        grant.value = await call(action, { client: client.value.trim(), entries })
      }
      if (action === 'revoke') {
        await call(action)
        grant.value = undefined
      }
      status.value = await call('access_status')
      if (!status.value?.enabled) grant.value = undefined
    }
  } catch (cause) {
    error.value = isWorkspaceError(cause, 'PRIVATE_CONFIRMATION_REQUIRED') ? '资料库包含私人内容，请明确授权后再备份。'
      : isWorkspaceError(cause, 'ACCESS_SOURCE_CHANGED') ? '条目版本或授权状态已变化，请刷新资料库后重新选择。'
      : isWorkspaceError(cause, 'OFFSITE_VERIFY_FAILED') ? '目标文件回读未通过，请检查设备连接并重新备份。'
      : action === 'offsite' ? '备份失败，请检查目标目录、写入权限和剩余空间。' : '操作失败，请检查资料库后重试。'
  } finally {
    busy.value = false
  }
}

onMounted(() => {
  if (!props.embedded) dialog.value?.showModal()
  if (props.page === 'access') void perform('access_status')
})
</script>

<template>
  <div v-if="embedded && page === 'access'" class="extension-body extension-body--embedded">
    <p class="extension-desc">仅本机只读。持有令牌的程序可查询所选普通条目的正文、历史版本时间和条目间关系。编辑后该条目失效。授权一小时，切库或退出后失效。</p>
    <template v-if="status?.enabled">
      <div class="extension-status-banner">
        <strong>{{ status.client }}</strong>
        <span>授权 {{ status.count }} 条 · 已查询 {{ status.calls }} 次 · 剩余约 {{ Math.ceil(status.seconds / 60) }} 分钟</span>
      </div>
      <template v-if="grant">
        <label class="extension-field">REST POST<input readonly :value="grant.base + '/v1/query'"></label>
        <label class="extension-field">MCP Streamable HTTP<input readonly :value="grant.base + '/mcp'"></label>
        <label class="extension-field">Bearer 令牌（仅本次显示）<input readonly :value="grant.token" @focus="($event.target as HTMLInputElement).select()"></label>
      </template>
      <div class="extension-actions">
        <button type="button" class="button" :disabled="busy" @click="perform('revoke')">立即撤销</button>
        <button type="button" class="button" :disabled="busy" @click="perform('access_status')">刷新授权状态</button>
      </div>
    </template>
    <template v-else-if="status">
      <div class="extension-inputs">
        <label class="extension-field">客户端名称
          <input v-model="client" placeholder="例如：本地脚本、外部助手" maxlength="60">
        </label>
        <label class="extension-field">筛选普通条目
          <input v-model="query" placeholder="按标题筛选可授权的普通条目">
        </label>
      </div>
      <div class="grant-list grant-list--embedded">
        <label v-for="item in filtered" :key="item.id"><input v-model="selected" type="checkbox" :value="item.id"
          :disabled="!selected.includes(item.id) && selected.length >= 50"> {{ item.title || '无标题' }} · v{{ item.version }}</label>
        <p v-if="!filtered.length" class="extension-empty">没有可授权的匹配条目。</p>
      </div>
      <div class="extension-actions">
        <button type="button" class="button button--primary" :disabled="busy || !client.trim() || !selected.length" @click="perform('grant')">授权所选 {{ selected.length }} 条并生成令牌</button>
        <button type="button" class="button" :disabled="busy" @click="perform('access_status')">刷新授权状态</button>
      </div>
    </template>
    <div v-else class="extension-actions">
      <button type="button" class="button" :disabled="busy" @click="perform('access_status')">读取授权状态</button>
    </div>
    <p v-if="busy" class="extension-hint" role="status">正在处理…</p>
    <p v-if="message" class="extension-notice" role="status">{{ message }}</p>
    <p v-if="error" class="extension-error" role="alert">{{ error }}</p>
  </div>
  <Teleport v-else to="body">
    <dialog ref="dialog" class="confirmation-dialog" aria-labelledby="extension-title"
      @cancel="busy && $event.preventDefault()" @close="emit('close')">
      <header class="dialog__header">
        <h2 id="extension-title">{{ title[page] }}</h2>
        <button class="button" :disabled="busy" @click="dialog?.close()">关闭</button>
      </header>
      <div class="dialog__body extension-body">
        <template v-if="page === 'chat_import'">
          <label>导出格式
            <select v-model="format" :disabled="busy">
              <option value="chatgpt">ChatGPT · conversations.json</option>
              <option value="qq">QQ · TXT</option>
              <option value="wechat">微信 · CSV</option>
            </select>
          </label>
          <p v-if="format === 'chatgpt'">请先解压导出包。读取会话当前分支的文本消息，暂不支持含图片或文件的消息。</p>
          <p v-else-if="format === 'qq'">每条消息以日期、时间和昵称开头，下一行起为正文。</p>
          <p v-else>使用带表头的 CSV，列名为时间、发送者、内容，或 time、sender、content。</p>
          <p>每个文件合并为一条私人笔记，保留导出原件。相同文件会跳过。</p>
          <button class="button button--primary" :disabled="busy" @click="perform(page)">选择文件并导入</button>
        </template>
        <template v-else-if="page === 'offsite'">
          <p>选择移动硬盘、已挂载的 NAS 或云盘同步目录，创建独立的 .zjb 加密备份并回读验证。云端上传进度请在同步客户端确认。</p>
          <label>备份口令（10–256 个字符）<input v-model="password" type="password" maxlength="256" autocomplete="new-password"></label>
          <label>再次输入口令<input v-model="confirm" type="password" maxlength="256" autocomplete="new-password"></label>
          <p>请妥善保管口令，丢失后无法恢复。可通过「从加密备份恢复」打开。</p>
          <label><input v-model="privateAllowed" type="checkbox"> 允许完整备份包含私人内容</label>
          <button class="button button--primary" :disabled="busy || password.length < 10 || password !== confirm" @click="perform(page)">选择目录并备份</button>
        </template>
        <template v-else>
          <p>仅本机只读。持有令牌的程序可查询所选普通条目的正文、历史版本时间和条目间关系。编辑后该条目失效。授权一小时，切库或退出后失效。</p>
          <template v-if="status?.enabled">
            <p>{{ status.client }} · 授权 {{ status.count }} 条 · 已查询 {{ status.calls }} 次 · 剩余约 {{ Math.ceil(status.seconds / 60) }} 分钟</p>
            <template v-if="grant">
              <label>REST POST<input readonly :value="grant.base + '/v1/query'"></label>
              <label>MCP Streamable HTTP<input readonly :value="grant.base + '/mcp'"></label>
              <label>Bearer 令牌（仅本次显示）<input readonly :value="grant.token" @focus="($event.target as HTMLInputElement).select()"></label>
            </template>
            <button class="button" :disabled="busy" @click="perform('revoke')">立即撤销</button>
          </template>
          <template v-else-if="status">
            <input v-model="client" aria-label="客户端名称" placeholder="客户端名称（用于识别授权）" maxlength="60">
            <input v-model="query" aria-label="筛选条目" placeholder="按标题筛选普通条目">
            <div class="grant-list">
              <label v-for="item in filtered" :key="item.id"><input v-model="selected" type="checkbox" :value="item.id"
                :disabled="!selected.includes(item.id) && selected.length >= 50"> {{ item.title || '无标题' }} · v{{ item.version }}</label>
              <p v-if="!filtered.length">没有可授权的匹配条目。</p>
            </div>
            <button class="button button--primary" :disabled="busy || !client.trim() || !selected.length" @click="perform('grant')">授权所选 {{ selected.length }} 条并生成令牌</button>
          </template>
          <button class="button" :disabled="busy" @click="perform('access_status')">刷新授权状态</button>
        </template>
        <p v-if="busy" role="status">正在处理…</p>
        <p v-if="message" role="status">{{ message }}</p>
        <p v-if="error" role="alert">{{ error }}</p>
      </div>
    </dialog>
  </Teleport>
</template>

<style scoped>
.extension-body { display: grid; gap: .75rem; overflow-wrap: anywhere; max-height: 70vh; overflow-y: auto; }
.extension-body input:not([type=checkbox]), select { display: block; width: 100%; padding: .45rem; color: inherit; background: inherit; border: 1px solid currentColor; border-radius: 5px; }
.grant-list { max-height: 25vh; overflow: auto; }
.grant-list label { display: block; padding: .3rem; }
.extension-body--embedded { max-height: none; overflow: visible; gap: 12px; }
.extension-body--embedded input:not([type=checkbox]), .extension-body--embedded select { border-color: var(--line); border-radius: 8px; background: var(--surface); padding: 7px 10px; }
.extension-desc { margin: 0; color: var(--muted); font-size: 13px; line-height: 1.6; }
.extension-inputs { display: grid; gap: 10px; grid-template-columns: repeat(auto-fit, minmax(220px, 1fr)); }
.extension-field { display: grid; gap: 4px; font-size: 12px; color: var(--muted); }
.extension-status-banner { display: flex; flex-wrap: wrap; align-items: baseline; gap: 8px; padding: 10px 12px; border-radius: 8px; background: color-mix(in srgb, var(--accent) 10%, transparent); font-size: 13px; }
.grant-list--embedded { max-height: 220px; border: 1px solid var(--line); border-radius: 8px; padding: 6px 8px; background: var(--surface); }
.extension-empty { margin: 6px; color: var(--muted); font-size: 12px; }
.extension-actions { display: flex; flex-wrap: wrap; gap: 8px; }
.extension-hint { margin: 0; color: var(--muted); font-size: 12px; }
.extension-notice { margin: 0; color: var(--accent); font-size: 12px; }
.extension-error { margin: 0; color: var(--danger, #c43e3e); font-size: 12px; }
</style>
