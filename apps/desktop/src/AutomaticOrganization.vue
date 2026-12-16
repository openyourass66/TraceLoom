<script setup lang="ts">
import { computed, onBeforeUnmount, onMounted, ref } from 'vue'
import {
  disableAutoMemory, disableAutomaticOrganization, enableAutoMemory, enableAutomaticOrganization,
  getAutoMemoryState, getAutomaticOrganization, getModelSettings, isWorkspaceError,
  updateAutomaticResult,
  type AutoMemoryState, type AutomaticOrganization, type AutomaticResult, type ModelProfile,
} from './workspace'

const props = defineProps<{ module: 'knowledge' | 'journal' }>()
const emit = defineEmits<{ close: []; openSource: [source: { entry_id: string; version: number }] }>()
const dialog = ref<HTMLDialogElement | null>(null)
const state = ref<AutomaticOrganization | null>(null)
const profiles = ref<ModelProfile[]>([])
const profileId = ref('')
const categoryScope = ref<string[]>([])
const confirmScope = ref(false)
const editing = ref<AutomaticResult | null>(null)
const withdrawing = ref<string | null>(null)
const form = ref({ summary: '', keywords: '', tags: '', category: '' })
const busy = ref(false)
const error = ref('')
const pageOffset = ref(0)
const memory = ref<AutoMemoryState | null>(null)
const memoryProfileId = ref('')
const confirmMemory = ref(false)
let timer: ReturnType<typeof setInterval>

const selected = computed(() => profiles.value.find((profile) => profile.id === profileId.value))
const memorySelected = computed(() => profiles.value.find((profile) => profile.id === memoryProfileId.value))
const statusLabels = { disabled: '已关闭', active: '已启用', budget: '等待预算可用', profile: '模型配置有变化，需要重新授权' }
const memoryLabels = statusLabels
const resultLabels = { running: '整理中', ready: '已生成', failed: '整理失败', stale: '来源或授权有变化', withdrawn: '已撤销' }

function describe(cause: unknown): string {
  if (isWorkspaceError(cause, 'ORGANIZATION_RESULT_CHANGED')) return '该结果已更新，请刷新后重试。'
  if (isWorkspaceError(cause, 'MODEL_SETTINGS_CHANGED')) return '模型配置已更新，请刷新后重新确认。'
  if (isWorkspaceError(cause, 'ORGANIZATION_CATEGORY_INVALID')) return '请选择资料库中已有的资料文件夹。'
  if (isWorkspaceError(cause, 'ORGANIZATION_SOURCE_CHANGED')) return '原文已超出本次授权范围。'
  if (isWorkspaceError(cause, 'SUMMARY_BUDGET_EXCEEDED')) return '当前剩余预算不足。'
  return '无法完成操作，请重试。'
}

async function perform(action: () => Promise<void>): Promise<void> {
  if (busy.value) return
  busy.value = true
  error.value = ''
  try {
    await action()
  } catch (cause) {
    error.value = describe(cause)
  } finally {
    busy.value = false
  }
}

async function refresh(): Promise<void> {
  state.value = await getAutomaticOrganization(pageOffset.value, props.module)
  memory.value = await getAutoMemoryState(props.module)
}

function authorize(): void {
  const profile = selected.value
  if (!profile || !confirmScope.value) return
  void perform(async () => {
    await enableAutomaticOrganization(profile, categoryScope.value, props.module)
    confirmScope.value = false
    await refresh()
  })
}

function revoke(): void {
  void perform(async () => {
    await disableAutomaticOrganization(props.module)
    confirmScope.value = false
    await refresh()
  })
}

function authorizeMemory(): void {
  const profile = memorySelected.value
  if (!profile || !confirmMemory.value) return
  void perform(async () => {
    await enableAutoMemory(profile, props.module)
    confirmMemory.value = false
    await refresh()
  })
}

function revokeMemory(): void {
  void perform(async () => {
    await disableAutoMemory(props.module)
    confirmMemory.value = false
    await refresh()
  })
}

function startEdit(record: AutomaticResult): void {
  if (!record.result) return
  form.value = {
    summary: record.result.summary, keywords: record.result.keywords.join('，'),
    tags: record.result.tags.join('，'), category: record.result.category ?? '',
  }
  editing.value = record
}

function splitLabels(value: string): string[] {
  return [...new Set(value.split(/[，,]/).map((label) => label.trim()).filter(Boolean))]
}

function saveEdit(): void {
  const record = editing.value
  if (!record) return
  void perform(async () => {
    await updateAutomaticResult(record, 'edit', {
      summary: form.value.summary.trim(), keywords: splitLabels(form.value.keywords),
      tags: splitLabels(form.value.tags), category: form.value.category || null,
    })
    editing.value = null
    await refresh()
  })
}

function change(record: AutomaticResult, action: 'lock' | 'unlock' | 'withdraw' | 'retry'): void {
  void perform(async () => {
    await updateAutomaticResult(record, action)
    withdrawing.value = null
    await refresh()
  })
}

function seek(offset: number): void {
  pageOffset.value = offset
  void perform(refresh)
}

onMounted(() => {
  // 自动整理属于模块内的短任务，用紧凑弹窗呈现，关闭后回到当前内容。
  dialog.value?.showModal()
  void perform(async () => {
    const settings = await getModelSettings()
    profiles.value = settings.profiles
    await refresh()
    profileId.value = state.value?.profile_id || settings.assignments.organization || ''
    memoryProfileId.value = memory.value?.profile_id || settings.assignments.memory_candidate || ''
    categoryScope.value = state.value?.allowed_categories ?? []
  })
  timer = setInterval(() => {
    if (!editing.value && !withdrawing.value && !busy.value) void refresh().catch(() => undefined)
  }, 3500)
})
onBeforeUnmount(() => clearInterval(timer))
</script>

<template>
  <Teleport to="body">
    <dialog ref="dialog" class="confirmation-dialog auto-dialog" aria-labelledby="automatic-title"
      @cancel="busy && $event.preventDefault()" @close="emit('close')">
      <header class="dialog__header">
        <div class="auto-heading">
          <h2 id="automatic-title">{{ module === 'journal' ? '日记自动处理' : '知识库自动整理' }}</h2>
          <p v-if="state" class="auto-status" role="status">
            状态 · {{ statusLabels[state.state] }}<template v-if="selected"> · {{ selected.name }}</template>
          </p>
        </div>
        <button type="button" class="button" :disabled="busy" @click="dialog?.close()">关闭</button>
      </header>
      <div class="dialog__body auto-body">
        <p v-if="error" role="alert">{{ error }}</p>
        <template v-if="state">
          <section class="auto-scope" aria-label="自动整理授权">
            <p role="note">
              自动整理始终开启脱敏。发送前会替换识别到的邮箱、大陆手机号、18 位身份证号和常见的 sk- 密钥、Bearer 令牌，并跳过命中规则的分类。
            </p>
            <template v-if="state.state === 'disabled' || state.state === 'profile'">
              <label>发送到
                <select v-model="profileId" :disabled="busy" @change="confirmScope = false">
                  <option value="">选择已保存的模型</option>
                  <option v-for="profile in profiles" :key="profile.id" :value="profile.id">{{ profile.name }} · {{ profile.model }}</option>
                </select>
              </label>
              <p v-if="!profiles.length">请先在「文件 → 模型设置」添加模型和单价。</p>
              <p v-if="selected">接收地址 {{ selected.endpoint }}</p>
              <fieldset v-if="selected && module === 'knowledge'" class="auto-categories" :disabled="busy">
                <legend>可发送并推荐的资料文件夹（可选）</legend>
                <label v-for="name in state.categories" :key="name">
                  <input v-model="categoryScope" type="checkbox" :value="name" :disabled="categoryScope.length >= 30 && !categoryScope.includes(name)"
                    @change="confirmScope = false" />{{ name }}
                </label>
              </fieldset>
              <label v-if="selected">
                <input v-model="confirmScope" type="checkbox" :disabled="busy" />
                {{ module === 'journal'
                  ? '允许自动发送此后新增或改版的普通日记标题和前 4,000 个正文字符，用于摘要与标签。'
                  : '允许自动发送此后新增或改版的普通知识资料的标题、前 4,000 个正文字符及上面勾选的文件夹。' }}
              </label>
              <div class="auto-actions">
                <button type="button" class="button button--primary" :disabled="busy || !selected || !confirmScope" @click="authorize">启用自动整理</button>
                <button v-if="state.state === 'profile'" type="button" class="button" :disabled="busy" @click="revoke">撤回授权</button>
              </div>
            </template>
            <template v-else>
              <p v-if="selected">{{ selected.name }} · {{ selected.endpoint }}</p>
              <p v-if="state.allowed_categories.length">授权文件夹 · {{ state.allowed_categories.join('、') }}</p>
              <button type="button" class="button" :disabled="busy" @click="revoke">撤回本模块授权</button>
            </template>
          </section>
          <section v-if="memory" class="auto-scope auto-memory" aria-label="自动生成待确认记忆">
            <h3>自动生成待确认记忆</h3>
            <p role="status">状态 · {{ memoryLabels[memory.state] }}</p>
            <template v-if="memory.state === 'disabled' || memory.state === 'profile'">
              <p role="note">
                开启后只生成至多一条记忆候选并放入「待确认」，不会直接写入长期记忆。发送前同样始终脱敏。
              </p>
              <label>使用模型
                <select v-model="memoryProfileId" :disabled="busy" @change="confirmMemory = false">
                  <option value="">选择已保存的模型</option>
                  <option v-for="profile in profiles" :key="profile.id" :value="profile.id">{{ profile.name }} · {{ profile.model }}</option>
                </select>
              </label>
              <label v-if="memorySelected">
                <input v-model="confirmMemory" type="checkbox" :disabled="busy" />
                允许自动发送此后新增或改版的普通{{ module === 'journal' ? '日记' : '知识资料' }}标题和前 2,000 个正文字符，用于生成待确认的记忆候选。
              </label>
              <div class="auto-actions">
                <button type="button" class="button button--primary" :disabled="busy || !memorySelected || !confirmMemory" @click="authorizeMemory">启用记忆候选</button>
                <button v-if="memory.state === 'profile'" type="button" class="button" :disabled="busy" @click="revokeMemory">撤回授权</button>
              </div>
            </template>
            <template v-else>
              <p>结果只进入「待确认」，不会直接写入长期记忆。</p>
              <button type="button" class="button" :disabled="busy" @click="revokeMemory">关闭记忆候选</button>
            </template>
          </section>
          <section class="auto-results" aria-labelledby="auto-results-title">
            <h3 id="auto-results-title">整理结果</h3>
            <p v-if="!state.records.length">暂无整理结果。</p>
            <article v-for="record in state.records" :key="record.id" class="auto-result">
              <h4>{{ record.title }}</h4>
              <p>{{ resultLabels[record.status] }} · 原文版本 {{ record.source_version }}
                <span v-if="record.current_version !== record.source_version"> · 原文已更新</span>
                <span v-if="record.is_private"> · 私密</span><span v-if="record.locked"> · 已锁定</span>
              </p>
              <form v-if="editing?.id === record.id" class="auto-edit" @submit.prevent="saveEdit">
                <label>摘要<textarea v-model="form.summary" maxlength="1500" rows="4" required /></label>
                <label>关键词<input v-model="form.keywords" maxlength="800" /></label>
                <label>标签<input v-model="form.tags" maxlength="800" /></label>
                <label v-if="module === 'knowledge'">建议文件夹<select v-model="form.category">
                  <option value="">无</option><option v-for="name in state.categories" :key="name">{{ name }}</option>
                </select></label>
                <div class="auto-actions">
                  <button type="submit" class="button button--primary" :disabled="busy || !form.summary.trim()">保存结果</button>
                  <button type="button" class="button" :disabled="busy" @click="editing = null">取消</button>
                </div>
              </form>
              <template v-else-if="record.result">
                <p>{{ record.result.summary }}</p>
                <p v-if="record.result.keywords.length">关键词 · {{ record.result.keywords.join('、') }}</p>
                <p v-if="record.result.tags.length">标签 · {{ record.result.tags.join('、') }}</p>
                <p v-if="record.result.category">建议文件夹 · {{ record.result.category }}</p>
                <div class="auto-actions">
                  <button v-if="!record.source_deleted" type="button" class="button" @click="emit('openSource', { entry_id: record.entry_id, version: record.source_version })">打开原文</button>
                  <button type="button" class="button" :disabled="busy" @click="change(record, record.locked ? 'unlock' : 'lock')">{{ record.locked ? '解锁' : '锁定' }}</button>
                  <button v-if="!record.locked" type="button" class="button" :disabled="busy" @click="startEdit(record)">编辑结果</button>
                  <button v-if="!record.locked && withdrawing !== record.id" type="button" class="button" :disabled="busy" @click="withdrawing = record.id">撤销结果…</button>
                  <template v-if="withdrawing === record.id">
                    <button type="button" class="button" :disabled="busy" @click="change(record, 'withdraw')">确认撤销</button>
                    <button type="button" class="button" :disabled="busy" @click="withdrawing = null">取消</button>
                  </template>
                </div>
              </template>
              <button v-else-if="record.retryable" type="button" class="button" :disabled="busy" @click="change(record, 'retry')">重试整理</button>
            </article>
            <div class="auto-actions">
              <button v-if="pageOffset" type="button" class="button" :disabled="busy" @click="seek(pageOffset - 50)">上一页</button>
              <button v-if="state.next_offset !== null" type="button" class="button" :disabled="busy" @click="seek(state.next_offset)">下一页</button>
            </div>
          </section>
        </template>
      </div>
    </dialog>
  </Teleport>
</template>

<style scoped>
.auto-dialog { width: min(40rem, calc(100% - 2rem)); }
.auto-heading { display: grid; gap: .15rem; }
.auto-heading h2 { margin: 0; }
.auto-status { margin: 0; color: var(--muted); font-size: 11px; }
.auto-body { max-height: 73vh; overflow: auto; }
.auto-scope { display: grid; gap: .45rem; }
.auto-scope p, .auto-result p { margin: .25rem 0; overflow-wrap: anywhere; }
.auto-categories, .auto-actions { display: flex; flex-wrap: wrap; gap: .45rem; }
.auto-results { margin-top: 1rem; }
.auto-result { border-block-start: 1px solid var(--line); padding-block: .6rem; }
.auto-result h4 { margin: 0; }
.auto-edit, .auto-edit label { display: grid; gap: .35rem; }
</style>
