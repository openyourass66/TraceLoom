<script setup lang="ts">
import { computed, onMounted, ref } from 'vue'
import UsageBudget from './UsageBudget.vue'
import {
  assignModel, deleteModel, getModelSettings, isWorkspaceError, saveModelProfile, testModel,
  type ModelProfile, type ModelProvider, type ModelTask,
} from './workspace'

const props = withDefaults(defineProps<{ embedded?: boolean }>(), {
  embedded: false,
})
const emit = defineEmits<{ close: [] }>()
const dialog = ref<HTMLDialogElement | null>(null)
const profiles = ref<ModelProfile[]>([])
const assignments = ref<Partial<Record<ModelTask, string>>>({})
const fallbacks = ref<Partial<Record<ModelTask, string>>>({})
const selected = ref<ModelProfile | null>(null)
const editing = ref(false)
const deleting = ref(false)
const busy = ref(false)
const message = ref('')
const error = ref('')
const requests = [
  { task: 'summary', title: '摘要' },
  { task: 'question', title: '问答与对话' },
  { task: 'memory_candidate', title: '待确认记忆' },
  { task: 'review', title: '回顾洞察' },
  { task: 'extraction', title: '结构化提取' },
  { task: 'duplicate_check', title: '资料查重' },
  { task: 'organization', title: '自动整理' },
] as const
const form = ref({ name: '', provider: 'GPT' as ModelProvider, model: '', endpoint: '', key: '',
  input: '', output: '', inputLimit: 128000 })
const endpoints: Record<string, string> = {
  GPT: 'https://api.openai.com/v1/responses',
  DeepSeek: 'https://api.deepseek.com/responses',
  '本地模型': 'http://127.0.0.1:11434/v1/responses',
}
const local = computed(() => String(form.value.provider) === '本地模型')
const changeEndpoint = computed(() => local.value || String(form.value.provider) === '兼容 API')

function price(text: string): number | null {
  const parts = /^(\d{1,4})(?:\.(\d{1,3}))?$/.exec(text.trim())
  if (!parts) return null
  return Number(parts[1]) * 1000 + Number((parts[2] ?? '').padEnd(3, '0'))
}

function configure(profile?: ModelProfile): void {
  selected.value = profile ?? null
  editing.value = true
  deleting.value = false
  error.value = ''
  message.value = ''
  form.value = profile
    ? { name: profile.name, provider: profile.provider, model: profile.model, endpoint: profile.endpoint,
      input: String(profile.input_price / 1000), output: String(profile.output_price / 1000),
      inputLimit: profile.input_limit, key: '' }
    : { name: '', provider: 'GPT', model: '', endpoint: endpoints.GPT, input: '', output: '',
      inputLimit: 128000, key: '' }
}

function providerChanged(): void {
  const provider = String(form.value.provider)
  if (provider === '兼容 API') {
    form.value.endpoint = ''
  } else {
    form.value.endpoint = endpoints[provider] ?? ''
  }
  if (provider === 'DeepSeek' && !form.value.model) form.value.model = 'deepseek-flash'
  if (provider === '本地模型') {
    form.value.input = '0'
    form.value.output = '0'
  }
  form.value.key = ''
}

function describe(error: unknown): string {
  for (const [code, label] of Object.entries({
    MODEL_FALLBACK_CONFLICT: '备用模型和默认模型相同，请重新选择。',
    MODEL_KEY_REQUIRED: '新配置或接收地址发生变化时需要输入 API 密钥。',
    MODEL_KEY_INVALID: 'API 密钥格式无效。',
    MODEL_SETTINGS_CHANGED: '配置已变更，请重新打开并编辑。',
    MODEL_SETTINGS_INVALID: '请检查模型名称、HTTPS 或本机 HTTP 地址、单价和输入上限。',
    MODEL_TEST_AUTH: '服务商拒绝了凭据。请检查 API 密钥和访问权限。',
    MODEL_TEST_REJECTED: '服务商拒绝读取模型列表。',
    MODEL_TEST_UNAVAILABLE: '无法读取模型列表，请检查地址和网络。',
  })) {
    if (isWorkspaceError(error, code)) return label
  }
  return '无法完成操作，请检查本机设置和 Windows 凭据管理器。'
}

async function perform(action: () => Promise<void>): Promise<void> {
  if (busy.value) return
  busy.value = true
  error.value = ''
  message.value = ''
  try {
    await action()
  } catch (cause) {
    error.value = describe(cause)
  } finally {
    busy.value = false
  }
}

async function reload(): Promise<void> {
  const result = await getModelSettings()
  profiles.value = result.profiles
  assignments.value = result.assignments
  fallbacks.value = result.fallbacks ?? {}
  window.dispatchEvent(new Event('zhiji:model-settings-changed'))
}

function save(): void {
  const value = form.value
  const localProfile = String(value.provider) === '本地模型'
  const input = localProfile ? 0 : price(value.input)
  const output = localProfile ? 0 : price(value.output)
  if (input === null || output === null || input > 1_000_000 || output > 1_000_000) {
    error.value = '请填写已确认的单价（元／百万 Token），最多保留三位小数。'
    return
  }
  void perform(async () => {
    const saved = await saveModelProfile({
      id: selected.value?.id, revision: selected.value?.revision,
      name: value.name, provider: value.provider, model: value.model, endpoint: value.endpoint,
      input_price: input, output_price: output, input_limit: value.inputLimit,
      api_key: localProfile ? undefined : (value.key || undefined),
    })
    form.value.key = ''
    selected.value = saved
    editing.value = false
    await reload()
    message.value = '模型配置已保存。'
  })
}

function changeAssignment(task: ModelTask, event: Event, fallback = false): void {
  const select = event.target as HTMLSelectElement
  const id = select.value
  select.value = (fallback ? fallbacks : assignments).value[task] || 'cc-switch'
  void perform(async () => {
    await assignModel(task, id, fallback)
    await reload()
    message.value = fallback ? '备用模型已更新。' : '默认模型已更新。'
  })
}

function check(profile: ModelProfile): void {
  void perform(async () => {
    const result = await testModel(profile.id)
    message.value = result.available ? '连接通过，模型已在服务商列表中找到。' : '连接通过，模型列表未包含所填模型。'
  })
}

function remove(): void {
  if (!selected.value || !deleting.value) return
  const id = selected.value.id
  void perform(async () => {
    await deleteModel(id)
    deleting.value = false
    editing.value = false
    selected.value = null
    await reload()
    message.value = '模型配置已删除。'
  })
}

function close(): void {
  form.value.key = ''
  dialog.value?.close()
}

onMounted(() => {
  if (!props.embedded) dialog.value?.showModal()
  void perform(reload)
})
</script>

<template>
  <div v-if="embedded" class="models-body models-body--embedded">
    <p v-if="error" class="settings-alert" role="alert">{{ error }}</p>
    <p v-if="message" class="settings-notice" role="status">{{ message }}</p>
    <template v-if="!editing">
      <section class="models-card" aria-labelledby="model-profiles-title">
        <div class="model-row">
          <div>
            <h3 id="model-profiles-title">模型配置</h3>
            <small class="models-sub">测试连接仅向所选端点请求模型列表；本地模型不会发送 API 密钥。</small>
          </div>
          <button type="button" class="button button--primary" :disabled="busy" @click="configure()">添加模型</button>
        </div>
        <p v-if="!profiles.length" class="models-empty">默认可使用 CC Switch 中已有的 DeepSeek 配置。</p>
        <ul v-else class="model-profiles">
          <li v-for="profile in profiles" :key="profile.id" class="model-row">
            <div><strong>{{ profile.name }}</strong><small>{{ profile.provider }} · {{ profile.model }}</small></div>
            <button type="button" class="button" :disabled="busy" @click="configure(profile)">编辑</button>
            <button type="button" class="button" :disabled="busy" @click="check(profile)">测试连接</button>
          </li>
        </ul>
      </section>
      <section class="models-card" aria-labelledby="model-defaults-title">
        <h3 id="model-defaults-title">按任务使用的默认模型</h3>
        <div class="models-select-list">
          <label v-for="item in requests" :key="item.task" class="model-row">
            <span>{{ item.title }}</span>
            <select :value="assignments[item.task] || 'cc-switch'" :disabled="busy" @change="changeAssignment(item.task, $event)">
              <option value="cc-switch">{{ item.task === 'organization' ? '在自动整理中选择' : 'CC Switch · DeepSeek' }}</option>
              <option v-for="profile in profiles" :key="profile.id" :value="profile.id">{{ profile.name }}</option>
            </select>
          </label>
        </div>
      </section>
      <section class="models-card" aria-labelledby="model-fallbacks-title">
        <h3 id="model-fallbacks-title">备用模型</h3>
        <small class="models-sub">失败后可手动切换。请重新预览并确认发送，系统不会自动重发。</small>
        <div class="models-select-list">
          <label v-for="item in requests.filter(row => row.task !== 'organization')" :key="item.task" class="model-row">
            <span>{{ item.title }}</span>
            <select :value="fallbacks[item.task] || 'cc-switch'" :disabled="busy"
              @change="changeAssignment(item.task, $event, true)">
              <option value="cc-switch">不设置</option>
              <option v-for="profile in profiles.filter(p => p.id !== assignments[item.task])"
                :key="profile.id" :value="profile.id">{{ profile.name }}</option>
            </select>
          </label>
        </div>
      </section>
      <section class="models-card models-card--budget">
        <UsageBudget :default-open="true" />
      </section>
    </template>
    <form v-else class="models-card model-fields" @submit.prevent="save">
      <h3>{{ selected ? '编辑模型配置' : '添加模型配置' }}</h3>
      <label>显示名称 <input v-model="form.name" required maxlength="80" /></label>
      <label>服务商
        <select v-model="form.provider" @change="providerChanged">
          <option>GPT</option><option>DeepSeek</option><option>兼容 API</option><option>本地模型</option>
        </select>
      </label>
      <label>模型名称 <input v-model="form.model" required maxlength="200" spellcheck="false" /></label>
      <label>Responses API 地址
        <input v-model="form.endpoint" type="url" required maxlength="400" :readonly="!changeEndpoint" spellcheck="false" />
        <small v-if="local">只接受 http://127.0.0.1:端口/v1/responses。使用本机 HTTP 直连，不发送密钥，也不会访问云端。</small>
      </label>
      <label v-if="!local">API 密钥
        <input v-model="form.key" type="password" autocomplete="new-password" :required="!selected" maxlength="2560"
          :placeholder="selected ? '沿用已保存密钥时留空' : ''" />
      </label>
      <label v-if="!local">输入单价（元／百万 Token） <input v-model="form.input" required inputmode="decimal" /></label>
      <label v-if="!local">输出单价（元／百万 Token） <input v-model="form.output" required inputmode="decimal" /></label>
      <p v-if="local">本地模型不使用 API 密钥，输入和输出单价固定为 0。任务分配、发送确认和审计记录仍会保留。</p>
      <label>服务商输入上限（Token）
        <input v-model.number="form.inputLimit" type="number" required min="2048" max="10000000" />
      </label>
      <p v-if="!local" class="models-sub">根据服务商的输入上限和单价预留预算。密钥保存在 Windows 凭据管理器。</p>
      <div class="model-row">
        <button type="submit" class="button button--primary" :disabled="busy || deleting">保存</button>
        <button type="button" class="button" :disabled="busy" @click="form.key = ''; editing = false">返回</button>
        <button v-if="selected && !deleting" type="button" class="button" :disabled="busy" @click="deleting = true">删除…</button>
        <template v-if="deleting">
          <span>删除此配置及其密钥？</span>
          <button type="button" class="button" :disabled="busy" @click="remove">确认删除</button>
          <button type="button" class="button" :disabled="busy" @click="deleting = false">取消删除</button>
        </template>
      </div>
    </form>
  </div>
  <Teleport v-else to="body">
    <dialog ref="dialog" class="confirmation-dialog models-dialog" aria-labelledby="models-title"
      @cancel="busy && $event.preventDefault()" @close="emit('close')">
      <header class="dialog__header">
        <h2 id="models-title">模型设置</h2>
        <button type="button" class="button" :disabled="busy" @click="close">关闭</button>
      </header>
      <div class="dialog__body models-body">
        <p v-if="error" role="alert">{{ error }}</p>
        <p v-if="message" role="status">{{ message }}</p>
        <template v-if="!editing">
          <section aria-labelledby="model-profiles-title">
            <div class="model-row"><h3 id="model-profiles-title">模型配置</h3>
              <button type="button" class="button button--primary" :disabled="busy" @click="configure()">添加模型</button>
            </div>
            <p v-if="!profiles.length">默认可使用 CC Switch 中已有的 DeepSeek 配置。</p>
            <ul v-else class="model-profiles">
              <li v-for="profile in profiles" :key="profile.id" class="model-row">
                <div><strong>{{ profile.name }}</strong><small>{{ profile.provider }} · {{ profile.model }}</small></div>
                <button type="button" class="button" :disabled="busy" @click="configure(profile)">编辑</button>
                <button type="button" class="button" :disabled="busy" @click="check(profile)">测试连接</button>
              </li>
            </ul>
            <small>测试连接仅向所选端点请求模型列表；本地模型不会发送 API 密钥。</small>
          </section>
          <section aria-labelledby="model-defaults-title">
            <h3 id="model-defaults-title">按任务使用的默认模型</h3>
            <label v-for="item in requests" :key="item.task" class="model-row">
              <span>{{ item.title }}</span>
              <select :value="assignments[item.task] || 'cc-switch'" :disabled="busy" @change="changeAssignment(item.task, $event)">
                <option value="cc-switch">{{ item.task === 'organization' ? '在自动整理中选择' : 'CC Switch · DeepSeek' }}</option>
                <option v-for="profile in profiles" :key="profile.id" :value="profile.id">{{ profile.name }}</option>
              </select>
            </label>
          </section>
          <section aria-labelledby="model-fallbacks-title">
            <h3 id="model-fallbacks-title">备用模型</h3>
            <small>失败后可手动切换。请重新预览并确认发送，系统不会自动重发。</small>
            <label v-for="item in requests.filter(row => row.task !== 'organization')" :key="item.task" class="model-row">
              <span>{{ item.title }}</span>
              <select :value="fallbacks[item.task] || 'cc-switch'" :disabled="busy"
                @change="changeAssignment(item.task, $event, true)">
                <option value="cc-switch">不设置</option>
                <option v-for="profile in profiles.filter(p => p.id !== assignments[item.task])"
                  :key="profile.id" :value="profile.id">{{ profile.name }}</option>
              </select>
            </label>
          </section>
          <UsageBudget />
        </template>
        <form v-else class="model-fields" @submit.prevent="save">
          <label>显示名称 <input v-model="form.name" required maxlength="80" /></label>
          <label>服务商
            <select v-model="form.provider" @change="providerChanged">
              <option>GPT</option><option>DeepSeek</option><option>兼容 API</option><option>本地模型</option>
            </select>
          </label>
          <label>模型名称 <input v-model="form.model" required maxlength="200" spellcheck="false" /></label>
          <label>Responses API 地址
            <input v-model="form.endpoint" type="url" required maxlength="400" :readonly="!changeEndpoint" spellcheck="false" />
            <small v-if="local">只接受 http://127.0.0.1:端口/v1/responses。使用本机 HTTP 直连，不发送密钥，也不会访问云端。</small>
          </label>
          <label v-if="!local">API 密钥
            <input v-model="form.key" type="password" autocomplete="new-password" :required="!selected" maxlength="2560"
              :placeholder="selected ? '沿用已保存密钥时留空' : ''" />
          </label>
          <label v-if="!local">输入单价（元／百万 Token） <input v-model="form.input" required inputmode="decimal" /></label>
          <label v-if="!local">输出单价（元／百万 Token） <input v-model="form.output" required inputmode="decimal" /></label>
          <p v-if="local">本地模型不使用 API 密钥，输入和输出单价固定为 0。任务分配、发送确认和审计记录仍会保留。</p>
          <label>服务商输入上限（Token）
            <input v-model.number="form.inputLimit" type="number" required min="2048" max="10000000" />
          </label>
          <p v-if="!local">根据服务商的输入上限和单价预留预算。密钥保存在 Windows 凭据管理器。</p>
          <div class="model-row">
            <button type="submit" class="button button--primary" :disabled="busy || deleting">保存</button>
            <button type="button" class="button" :disabled="busy" @click="form.key = ''; editing = false">返回</button>
            <button v-if="selected && !deleting" type="button" class="button" :disabled="busy" @click="deleting = true">删除…</button>
            <template v-if="deleting">
              <span>删除此配置及其密钥？</span>
              <button type="button" class="button" :disabled="busy" @click="remove">确认删除</button>
              <button type="button" class="button" :disabled="busy" @click="deleting = false">取消删除</button>
            </template>
          </div>
        </form>
      </div>
    </dialog>
  </Teleport>
</template>

<style scoped>
.models-dialog { width: min(42rem, calc(100% - 2rem)); }
.models-body { max-height: 74vh; overflow: auto; }
.models-body section + section { margin-top: 1rem; }
.model-row { display: flex; flex-wrap: wrap; align-items: center; gap: .5rem; }
.model-row > :first-child { margin-inline-end: auto; }
.model-row small { display: block; }
.model-profiles { list-style: none; margin: 0 0 .5rem; padding: 0; }
.model-profiles li { border-bottom: 1px solid var(--line); padding-block: .5rem; }
.model-fields { display: grid; gap: .55rem; }
.model-fields label { display: grid; gap: .2rem; }
.models-body--embedded {
  max-height: none;
  overflow: visible;
  display: grid;
  gap: 14px;
}
.models-body--embedded section + section { margin-top: 0; }
.models-card {
  display: grid;
  gap: 10px;
  padding: 16px 18px;
  border: 1px solid var(--line);
  border-radius: 12px;
  background: var(--paper, var(--surface));
}
.models-card h3 { margin: 0; font-size: 14px; }
.models-sub { color: var(--muted); font-size: 12px; margin: 2px 0 0; display: block; }
.models-empty { margin: 2px 0 0; color: var(--muted); font-size: 12px; }
.models-select-list { display: grid; gap: 10px; }
.models-select-list select {
  min-width: 12rem;
  max-width: 100%;
  padding: 6px 10px;
  border: 1px solid var(--line);
  border-radius: 8px;
  background: var(--surface);
  color: var(--text);
}
.models-card--budget :deep(.usage-budget) { margin-top: 0; border-top: 0; padding-top: 0; }
.settings-alert { margin: 0; padding: 10px 12px; border-radius: 8px; background: color-mix(in srgb, var(--danger, #c43e3e) 10%, transparent); color: var(--danger, #c43e3e); font-size: 12px; }
.settings-notice { margin: 0; padding: 10px 12px; border-radius: 8px; background: color-mix(in srgb, var(--accent) 10%, transparent); color: var(--accent); font-size: 12px; }
.model-fields input, .model-fields select { width: 100%; min-width: 0; padding: 7px 10px; border: 1px solid var(--line); border-radius: 8px; background: var(--surface); color: var(--text); }
</style>
