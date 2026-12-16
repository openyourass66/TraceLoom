<script setup lang="ts">
import { onMounted, ref } from 'vue'
import { getCloudAudit, getCloudRequest, type CloudAuditRecord } from './workspace'

const props = withDefaults(defineProps<{ embedded?: boolean }>(), {
  embedded: false,
})
const emit = defineEmits<{ close: [] }>()
const dialog = ref<HTMLDialogElement | null>(null)
const records = ref<CloudAuditRecord[]>([])
const nextOffset = ref<number | null>(0)
const opened = ref<CloudAuditRecord & { request_body: string } | null>(null)
const busy = ref(false)
const error = ref('')
const statuses = { attempted: '已尝试', responded: '已响应', rejected: '已拒绝', uncertain: '结果未知' }
const workflows: Record<string, string> = {
  summary: '摘要',
  question: '问答',
  chat: '普通对话',
  library_chat: '资料库对话',
  memory_candidate: '待确认记忆',
  organization: '自动整理',
  review: '回顾洞察',
  extraction: '结构化提取',
  duplicate_check: '资料查重',
}
const time = new Intl.DateTimeFormat('zh-CN', { dateStyle: 'medium', timeStyle: 'medium' })

async function load(): Promise<void> {
  if (busy.value || nextOffset.value === null) return
  busy.value = true
  error.value = ''
  try {
    const page = await getCloudAudit(nextOffset.value)
    records.value.push(...page.records)
    nextOffset.value = page.next_offset
  } catch {
    error.value = '无法读取发送历史。'
  } finally {
    busy.value = false
  }
}

async function show(record: CloudAuditRecord): Promise<void> {
  if (busy.value) return
  busy.value = true
  error.value = ''
  opened.value = null
  try {
    opened.value = await getCloudRequest(record.id)
  } catch {
    error.value = '无法读取所选请求。'
  } finally {
    busy.value = false
  }
}

onMounted(() => {
  if (!props.embedded) dialog.value?.showModal()
  void load()
})
</script>

<template>
  <div v-if="embedded" class="audit-body audit-body--embedded" :aria-busy="busy">
    <p v-if="error" role="alert">{{ error }}</p>
    <p v-if="!records.length && !busy && !error" class="audit-empty">此资料库暂无云端发送记录。</p>
    <ul v-if="records.length" class="audit-list">
      <li v-for="record in records" :key="record.id">
        <div>
          <strong>{{ workflows[record.workflow] || record.workflow }}</strong>
          <p>{{ time.format(new Date(record.sent_at)) }} · {{ record.provider }} · {{ record.model }} · {{ statuses[record.status] }}<span v-if="record.is_private"> · 私密</span></p>
        </div>
        <button type="button" class="button" :disabled="busy" @click="show(record)">查看请求</button>
      </li>
    </ul>
    <button v-if="nextOffset !== null && !busy" type="button" class="button" @click="load">{{ error && !records.length ? '重试' : '加载更多' }}</button>
    <section v-if="opened" class="audit-request" aria-label="实际请求内容">
      <h3>实际请求内容</h3>
      <p>{{ opened.endpoint }} · {{ time.format(new Date(opened.sent_at)) }}</p>
      <pre>{{ opened.request_body }}</pre>
    </section>
  </div>
  <Teleport v-else to="body">
    <dialog ref="dialog" class="confirmation-dialog audit-dialog" aria-labelledby="audit-title" @close="emit('close')">
      <header class="dialog__header">
        <h2 id="audit-title">云端发送记录</h2>
        <button type="button" class="button" @click="dialog?.close()">关闭</button>
      </header>
      <div class="dialog__body audit-body" :aria-busy="busy">
        <p v-if="error" role="alert">{{ error }}</p>
        <p v-if="!records.length && !busy && !error">此资料库暂无云端发送记录。</p>
        <ul v-if="records.length" class="audit-list">
          <li v-for="record in records" :key="record.id">
            <div>
              <strong>{{ workflows[record.workflow] || record.workflow }}</strong>
              <p>{{ time.format(new Date(record.sent_at)) }} · {{ record.provider }} · {{ record.model }} · {{ statuses[record.status] }}<span v-if="record.is_private"> · 私密</span></p>
            </div>
            <button type="button" class="button" :disabled="busy" @click="show(record)">查看请求</button>
          </li>
        </ul>
        <button v-if="nextOffset !== null && !busy" type="button" class="button" @click="load">{{ error && !records.length ? '重试' : '加载更多' }}</button>
        <section v-if="opened" class="audit-request" aria-label="实际请求内容">
          <h3>实际请求内容</h3>
          <p>{{ opened.endpoint }} · {{ time.format(new Date(opened.sent_at)) }}</p>
          <pre>{{ opened.request_body }}</pre>
        </section>
      </div>
    </dialog>
  </Teleport>
</template>

<style scoped>
.audit-dialog { width: min(49rem, calc(100% - 2rem)); }
.audit-body { max-height: 72vh; overflow: auto; }
.audit-body--embedded { max-height: none; overflow: visible; }
.audit-empty { margin: 0; color: var(--muted); font-size: 13px; }
.audit-list { list-style: none; margin: 0; padding: 0; }
.audit-list li { display: flex; justify-content: space-between; align-items: center; flex-wrap: wrap; gap: .4rem; border-bottom: 1px solid var(--line); padding-block: .55rem; }
.audit-list p, .audit-request p { margin: .25rem 0; color: var(--muted); overflow-wrap: anywhere; }
.audit-request pre { white-space: pre-wrap; overflow-wrap: anywhere; padding: .65rem; background: var(--sidebar); }
</style>
