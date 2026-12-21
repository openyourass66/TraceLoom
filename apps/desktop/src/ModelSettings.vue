<script setup lang="ts">
import { computed, onMounted, ref, watch } from 'vue'
import {
  assignModel, deleteModel, getModelSettings, inspectModel, isWorkspaceError, saveModelProfile,
  type ModelProfile, type ModelProvider, type ModelTask,
} from './workspace'

import ModelFields from './ModelFields.vue'

const props = withDefaults(defineProps<{
  embedded?: boolean
}>(), {
  embedded: false,
})
const emit = defineEmits<{ close: [] }>()
const dialog = ref<HTMLDialogElement | null>(null)
const profiles = ref<ModelProfile[]>([])
const assignments = ref<Partial<Record<ModelTask, string>>>({})
const selected = ref<ModelProfile | null>(null)
const editing = ref(false)
const deleting = ref(false)
const busy = ref(false)
const message = ref('')
const error = ref('')
const requests = [
  { task: 'question', title: '问答助手' },
  { task: 'analysis', title: '每周回顾' },
  { task: 'timeline', title: '事件时间线' },
] as const
const form = ref({ model: '', endpoint: '', key: '' })
const models = ref<string[]>([])
const local = computed(() => /^http:\/\/127\.0\.0\.1:\d+(?:\/|$)/.test(form.value.endpoint.trim()))
const endpoint = computed(() => {
  const url = form.value.endpoint.trim().replace(/\/+$/, '')
  if (!url || /\/(responses|chat\/completions)$/.test(url)) return url
  const base = /^https?:\/\/[^/]+$/.test(url) ? url + '/v1' : url
  return base + (local.value ? '/responses' : '/chat/completions')
})
const provider = computed<ModelProvider>(() => {
  if (local.value) return '本地模型'
  if (selected.value?.endpoint === endpoint.value) return selected.value.provider
  if (endpoint.value === 'https://api.openai.com/v1/responses') return 'GPT'
  if (endpoint.value === 'https://api.deepseek.com/responses') return 'DeepSeek'
  return '兼容 API'
})
const reuseKey = computed(() => !!selected.value && selected.value.endpoint === endpoint.value)

watch([endpoint, () => form.value.key], () => {
  models.value = []
  error.value = message.value = ''
}, { flush: 'sync' })

watch(() => form.value.model, () => {
  if (editing.value) error.value = message.value = ''
}, { flush: 'sync' })

function validateEndpoint(): boolean {
  if (local.value && /^http:\/\/127\.0\.0\.1:\d+\/v1\/responses$/.test(endpoint.value)) return true
  try {
    const url = new URL(endpoint.value)
    if (url.protocol === 'https:' && !url.username && !url.password &&
        !/[?#\\]/.test(endpoint.value) && endpoint.value.length <= 400 &&
        !/\/\.{1,2}\//.test(endpoint.value) && /^\/(?:[\w.-]+\/)*(responses|chat\/completions)$/.test(url.pathname)) return true
  } catch { /* Show the same hint for incomplete addresses. */ }
  error.value = '请检查 API 地址，云端地址应以 https:// 开头。'
  return false
}

function inspect(action: 'models' | 'probe') {
  void perform(async () => {
    if (!validateEndpoint()) return
    const value = form.value
    if (action === 'models') models.value = []
    if (action === 'probe' && !value.model.trim()) {
      error.value = '请先输入模型名称，或从模型列表选择。'
      return
    }
    const address = endpoint.value
    const key = local.value ? '' : value.key.trim()
    const model = value.model
    const result = await inspectModel(action, {
      id: selected.value?.id, revision: selected.value?.revision, name: '连接测试',
      provider: provider.value, model: action === 'models' ? 'list' : model,
      endpoint: address, api_key: key || undefined,
    })
    if (address !== endpoint.value || key !== (local.value ? '' : form.value.key.trim()) || model !== form.value.model) return
    if (action === 'models') {
      models.value = result.models ?? []
      message.value = models.value.length ? '' : '未返回可用模型，请手动填写模型名称。'
    } else {
      message.value = '连接成功，模型已响应。'
    }
  })
}

function configure(profile?: ModelProfile): void {
  models.value = []
  selected.value = profile ?? null
  editing.value = true
  deleting.value = false
  error.value = ''
  message.value = ''
  form.value = { model: profile?.model ?? '', endpoint: profile?.endpoint ?? '', key: '' }
}

function describe(cause: unknown): string {
  for (const [code, label] of Object.entries({
    MODEL_FALLBACK_CONFLICT: '备用模型不能与默认模型相同，请重新选择。',
    MODEL_KEY_REQUIRED: '新建配置或修改接口地址时，需要输入 API 密钥。',
    MODEL_KEY_INVALID: 'API 密钥格式无效。',
    MODEL_SETTINGS_CHANGED: '配置已变更，请重新打开后再编辑。',
    MODEL_SETTINGS_INVALID: '请检查模型名称与接口地址（云端需 HTTPS，本地需 http://127.0.0.1:端口/v1/responses）。',
    MODEL_TEST_AUTH: '服务商拒绝了凭据，请检查 API 密钥和访问权限。',
    MODEL_TEST_REJECTED: '服务商拒绝请求，请检查接口路径、权限或是否支持模型列表。',
    MODEL_TEST_LIMIT: '请求过于频繁或配额不足，请检查账户额度后重试。',
    MODEL_TEST_MODEL: '服务商拒绝模型请求，请核对模型名称和接口地址。',
    MODEL_TEST_FORMAT: '模型未返回有效内容，请检查接口地址。',
    MODEL_TEST_UNAVAILABLE: '无法连接服务商，请检查接口地址和网络。',
  })) {
    if (isWorkspaceError(cause, code)) return label
  }
  return '操作失败，请检查配置和本机凭据管理器。'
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
  window.dispatchEvent(new Event('zhiji:model-settings-changed'))
}

function save(): void {
  const value = form.value
  void perform(async () => {
    if (!validateEndpoint()) return
    if (!/^[!-~]+$/.test(value.model.trim())) {
      error.value = '模型名称请填写服务商提供的模型 ID，不能包含空格或中文。'
      return
    }
    const saved = await saveModelProfile({
      id: selected.value?.id,
      revision: selected.value?.revision,
      name: selected.value?.model === value.model.trim() ? selected.value.name : value.model.trim().slice(0, 80),
      provider: provider.value,
      model: value.model,
      endpoint: endpoint.value,
      input_price: local.value ? 0 : selected.value?.input_price ?? 0,
      output_price: local.value ? 0 : selected.value?.output_price ?? 0,
      input_limit: selected.value?.input_limit ?? 128000,
      api_key: local.value ? undefined : (value.key.trim() || undefined),
    })
    form.value.key = ''
    selected.value = saved
    editing.value = false
    await reload()
    message.value = requests.some(item => assignments.value[item.task] === saved.id)
      ? '模型配置已保存。'
      : '模型已保存。请在下方「默认模型」中选择使用它的功能。'
  })
}

function changeAssignment(task: ModelTask, event: Event): void {
  const select = event.target as HTMLSelectElement
  const id = select.value
  select.value = assignments.value[task] || ''
  void perform(async () => {
    await assignModel(task, id, false)
    await reload()
    message.value = '默认模型已更新。'
  })
}

function check(profile: ModelProfile): void {
  void perform(async () => {
    await inspectModel('probe', { id: profile.id, revision: profile.revision, name: profile.name,
      provider: profile.provider, model: profile.model, endpoint: profile.endpoint })
    message.value = '连接成功，模型已响应。'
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
    <p v-if="error && !editing" class="settings-alert" role="alert">{{ error }}</p>
    <p v-if="message && !editing" class="settings-notice" role="status">{{ message }}</p>

    <template v-if="!editing">
      <section class="models-card" aria-labelledby="model-profiles-title">
        <div class="models-card__head">
          <div>
            <h3 id="model-profiles-title">模型服务</h3>
            <small class="models-sub">支持 OpenAI、DeepSeek、本机模型，以及兼容 Chat Completions 或 Responses 的服务。</small>
          </div>
          <button type="button" class="button button--primary" :disabled="busy" @click="configure()">添加模型</button>
        </div>
        <p v-if="!profiles.length" class="models-empty">尚未配置模型。</p>
        <ul v-else class="model-profiles">
          <li v-for="profile in profiles" :key="profile.id" class="model-row">
            <div class="model-row__meta">
              <strong>{{ profile.name }}</strong>
              <small>{{ profile.provider }} · {{ profile.model }}</small>
            </div>
            <div class="model-row__actions">
              <button type="button" class="button" :disabled="busy" @click="check(profile)">测试连接</button>
              <button type="button" class="button" :disabled="busy" @click="configure(profile)">编辑</button>
            </div>
          </li>
        </ul>
      </section>

      <section v-if="profiles.length" class="models-card" aria-labelledby="model-defaults-title">
        <div class="models-card__head">
          <div>
            <h3 id="model-defaults-title">默认模型</h3>
            <small class="models-sub">为不同 AI 功能指定默认使用的模型。</small>
          </div>
        </div>
        <div class="models-select-list">
          <label v-for="item in requests" :key="item.task" class="model-select-row">
            <span>{{ item.title }}</span>
            <select :value="assignments[item.task] || ''" :disabled="busy" @change="changeAssignment(item.task, $event)">
              <option value="">未配置</option>
              <option v-for="profile in profiles" :key="profile.id" :value="profile.id">{{ profile.name }}</option>
            </select>
          </label>
        </div>
      </section>
    </template>

    <form v-else class="models-card model-fields" @submit.prevent="save">
      <div class="models-card__head">
        <h3>{{ selected ? '编辑模型配置' : '添加模型配置' }}</h3>
      </div>
      <ModelFields v-model="form" :models="models" :local="local" :reuse-key="reuseKey" :busy="busy"
        @fetch="inspect('models')" @manual="models = []" />
      <p v-if="error" class="settings-alert" role="alert">{{ error }}</p>
      <p v-if="message" class="settings-notice" role="status">{{ message }}</p>
      <div class="model-form-actions">
        <button type="button" class="button" :disabled="busy || !form.endpoint.trim() || !form.model.trim() || !(local || reuseKey || form.key.trim())"
          title="发送固定短消息，可能产生少量费用" @click="inspect('probe')">测试连接</button>
        <button type="submit" class="button button--primary" :disabled="busy || deleting">保存</button>
        <button type="button" class="button" :disabled="busy" @click="form.key = ''; editing = false">取消</button>
        <button
          v-if="selected && !deleting"
          type="button"
          class="button button--danger-ghost"
          :disabled="busy"
          @click="deleting = true"
        >
          删除配置
        </button>
        <template v-if="deleting">
          <span class="models-delete-confirm">确认删除此配置及密钥？</span>
          <button type="button" class="button button--danger" :disabled="busy" @click="remove">确认删除</button>
          <button type="button" class="button" :disabled="busy" @click="deleting = false">取消</button>
        </template>
      </div>
    </form>
  </div>

  <Teleport v-else to="body">
    <dialog
      ref="dialog"
      class="confirmation-dialog models-dialog"
      aria-labelledby="models-title"
      @cancel="busy && $event.preventDefault()"
      @close="emit('close')"
    >
      <header class="dialog__header">
        <h2 id="models-title">模型设置</h2>
        <button type="button" class="button" :disabled="busy" @click="close">关闭</button>
      </header>
      <div class="dialog__body models-body">
        <p v-if="error && !editing" class="settings-alert" role="alert">{{ error }}</p>
        <p v-if="message && !editing" class="settings-notice" role="status">{{ message }}</p>
        <template v-if="!editing">
          <section aria-labelledby="dialog-model-profiles-title">
            <div class="model-row">
              <h3 id="dialog-model-profiles-title">模型服务</h3>
              <button type="button" class="button button--primary" :disabled="busy" @click="configure()">添加模型</button>
            </div>
            <p v-if="!profiles.length" class="models-empty">尚未配置模型。</p>
            <ul v-else class="model-profiles">
              <li v-for="profile in profiles" :key="profile.id" class="model-row">
                <div class="model-row__meta">
                  <strong>{{ profile.name }}</strong>
                  <small>{{ profile.provider }} · {{ profile.model }}</small>
                </div>
                <div class="model-row__actions">
                  <button type="button" class="button" :disabled="busy" @click="check(profile)">测试连接</button>
                  <button type="button" class="button" :disabled="busy" @click="configure(profile)">编辑</button>
                </div>
              </li>
            </ul>
          </section>
          <section v-if="profiles.length" aria-labelledby="dialog-model-defaults-title">
            <h3 id="dialog-model-defaults-title">默认模型</h3>
            <div class="models-select-list">
              <label v-for="item in requests" :key="item.task" class="model-select-row">
                <span>{{ item.title }}</span>
                <select :value="assignments[item.task] || ''" :disabled="busy" @change="changeAssignment(item.task, $event)">
                  <option value="">未配置</option>
                  <option v-for="profile in profiles" :key="profile.id" :value="profile.id">{{ profile.name }}</option>
                </select>
              </label>
            </div>
          </section>
        </template>
        <form v-else class="model-fields" @submit.prevent="save">
          <ModelFields v-model="form" :models="models" :local="local" :reuse-key="reuseKey" :busy="busy"
            @fetch="inspect('models')" @manual="models = []" />
          <p v-if="error" class="settings-alert" role="alert">{{ error }}</p>
          <p v-if="message" class="settings-notice" role="status">{{ message }}</p>
          <div class="model-form-actions">
            <button type="button" class="button" :disabled="busy || !form.endpoint.trim() || !form.model.trim() || !(local || reuseKey || form.key.trim())"
              title="发送固定短消息，可能产生少量费用" @click="inspect('probe')">测试连接</button>
            <button type="submit" class="button button--primary" :disabled="busy || deleting">保存</button>
            <button type="button" class="button" :disabled="busy" @click="form.key = ''; editing = false">取消</button>
            <button v-if="selected && !deleting" type="button" class="button" :disabled="busy" @click="deleting = true">删除配置</button>
            <template v-if="deleting">
              <span class="models-delete-confirm">确认删除？</span>
              <button type="button" class="button button--danger" :disabled="busy" @click="remove">确认删除</button>
              <button type="button" class="button" :disabled="busy" @click="deleting = false">取消</button>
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
.models-body--embedded {
  max-height: none;
  overflow: visible;
  display: grid;
  gap: 16px;
}
.models-body--embedded section + section { margin-top: 0; }

.models-card {
  display: grid;
  gap: 14px;
  padding: 18px 20px;
  border: 1px solid var(--line);
  border-radius: 14px;
  background: var(--paper, var(--surface));
}
.models-card__head {
  display: flex;
  align-items: flex-start;
  justify-content: space-between;
  gap: 12px;
}
.models-card h3 {
  margin: 0;
  font-size: 14px;
  font-weight: 650;
  color: var(--text);
}
.models-sub {
  overflow-wrap: anywhere;
  display: block;
  margin: 3px 0 0;
  color: var(--muted);
  font-size: 12px;
  line-height: 1.5;
}
.models-empty {
  margin: 0;
  padding: 12px 14px;
  border-radius: 10px;
  background: color-mix(in srgb, var(--surface) 75%, var(--bg));
  color: var(--muted);
  font-size: 12px;
}

.model-profiles {
  list-style: none;
  margin: 0;
  padding: 0;
  display: grid;
}
.model-row {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  justify-content: space-between;
  gap: 12px;
  padding-block: 10px;
  border-top: 1px solid color-mix(in srgb, var(--line) 75%, transparent);
}
.model-profiles > .model-row:first-child {
  padding-top: 2px;
  border-top: 0;
}
.model-row__meta {
  display: grid;
  gap: 2px;
  min-width: 0;
}
.model-row__meta strong {
  font-size: 13px;
  font-weight: 600;
  color: var(--text);
}
.model-row__meta small {
  font-size: 12px;
  color: var(--muted);
}
.model-row__actions {
  display: flex;
  align-items: center;
  gap: 8px;
}

.models-select-list {
  display: grid;
  gap: 10px;
}
.model-select-row {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 16px;
  padding-top: 10px;
  border-top: 1px solid color-mix(in srgb, var(--line) 75%, transparent);
  font-size: 13px;
  color: var(--text);
}
.model-select-row:first-child {
  padding-top: 2px;
  border-top: 0;
}
.models-select-list select {
  min-width: 12rem;
  max-width: 100%;
  padding: 7px 10px;
  border: 1px solid var(--line);
  border-radius: 8px;
  background: var(--surface);
  color: var(--text);
  font-size: 13px;
}

.model-fields {
  display: grid;
  grid-template-columns: minmax(0, 1fr);
  gap: 12px;
}
.model-form-actions {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 8px;
  padding-top: 4px;
}
.models-delete-confirm {
  font-size: 12px;
  color: var(--danger, #c43e3e);
  margin-inline-start: auto;
}
.button--danger-ghost {
  margin-inline-start: auto;
  color: var(--danger, #c43e3e);
}
.button--danger {
  border-color: var(--danger, #c43e3e);
  background: var(--danger, #c43e3e);
  color: #fff;
}

.settings-alert {
  margin: 0;
  padding: 10px 12px;
  border-radius: 10px;
  background: color-mix(in srgb, var(--danger, #c43e3e) 10%, transparent);
  color: var(--danger, #c43e3e);
  font-size: 12px;
}
.settings-notice {
  margin: 0;
  padding: 10px 12px;
  border-radius: 10px;
  background: color-mix(in srgb, var(--accent) 10%, transparent);
  color: var(--accent);
  font-size: 12px;
}
</style>
