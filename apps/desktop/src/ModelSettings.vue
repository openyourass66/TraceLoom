<script setup lang="ts">
import { computed, onMounted, ref } from 'vue'
import {
  assignModel, deleteModel, getModelSettings, isWorkspaceError, saveModelProfile, testModel,
  type ModelProfile, type ModelProvider, type ModelTask,
} from './workspace'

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
const form = ref({
  name: '',
  provider: 'GPT' as ModelProvider,
  model: '',
  endpoint: '',
  key: '',
})
const endpoints: Record<string, string> = {
  GPT: 'https://api.openai.com/v1/responses',
  DeepSeek: 'https://api.deepseek.com/responses',
  '本地模型': 'http://127.0.0.1:11434/v1/responses',
}
const local = computed(() => String(form.value.provider) === '本地模型')
const changeEndpoint = computed(() => local.value || String(form.value.provider) === '兼容 API')

function configure(profile?: ModelProfile): void {
  selected.value = profile ?? null
  editing.value = true
  deleting.value = false
  error.value = ''
  message.value = ''
  form.value = profile
    ? {
        name: profile.name,
        provider: profile.provider,
        model: profile.model,
        endpoint: profile.endpoint,
        key: '',
      }
    : {
        name: '',
        provider: 'GPT',
        model: '',
        endpoint: endpoints.GPT,
        key: '',
      }
}

function providerChanged(): void {
  const provider = String(form.value.provider)
  if (provider === '兼容 API') {
    form.value.endpoint = ''
  } else {
    form.value.endpoint = endpoints[provider] ?? ''
  }
  if (provider === 'DeepSeek' && !form.value.model) form.value.model = 'deepseek-chat'
  form.value.key = ''
}

function describe(cause: unknown): string {
  for (const [code, label] of Object.entries({
    MODEL_FALLBACK_CONFLICT: '备用模型不能与默认模型相同，请重新选择。',
    MODEL_KEY_REQUIRED: '新建配置或修改接口地址时，需要输入 API 密钥。',
    MODEL_KEY_INVALID: 'API 密钥格式无效。',
    MODEL_SETTINGS_CHANGED: '配置已变更，请重新打开后再编辑。',
    MODEL_SETTINGS_INVALID: '请检查模型名称与接口地址（云端需 HTTPS，本地需 http://127.0.0.1:端口/v1/responses）。',
    MODEL_TEST_AUTH: '服务商拒绝了凭据，请检查 API 密钥和访问权限。',
    MODEL_TEST_REJECTED: '服务商拒绝读取模型列表。',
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
  const localProfile = String(value.provider) === '本地模型'
  void perform(async () => {
    const saved = await saveModelProfile({
      id: selected.value?.id,
      revision: selected.value?.revision,
      name: value.name,
      provider: value.provider,
      model: value.model,
      endpoint: value.endpoint,
      input_price: 0,
      output_price: 0,
      input_limit: selected.value?.input_limit ?? 128000,
      api_key: localProfile ? undefined : (value.key || undefined),
    })
    form.value.key = ''
    selected.value = saved
    editing.value = false
    await reload()
    message.value = '模型配置已保存。'
  })
}

function changeAssignment(task: ModelTask, event: Event): void {
  const select = event.target as HTMLSelectElement
  const id = select.value
  select.value = assignments.value[task] || 'cc-switch'
  void perform(async () => {
    await assignModel(task, id, false)
    await reload()
    message.value = '默认模型已更新。'
  })
}

function check(profile: ModelProfile): void {
  void perform(async () => {
    const result = await testModel(profile.id)
    message.value = result.available
      ? '连接成功，模型可用。'
      : '接口连通，但服务商模型列表中未包含所填模型名。'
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
        <div class="models-card__head">
          <div>
            <h3 id="model-profiles-title">模型服务</h3>
            <small class="models-sub">支持 OpenAI、DeepSeek、兼容 Responses API 及本机模型。</small>
          </div>
          <button type="button" class="button button--primary" :disabled="busy" @click="configure()">添加模型</button>
        </div>
        <p v-if="!profiles.length" class="models-empty">尚未添加自定义模型，当前默认使用系统内置配置。</p>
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

      <section class="models-card" aria-labelledby="model-defaults-title">
        <div class="models-card__head">
          <div>
            <h3 id="model-defaults-title">默认模型</h3>
            <small class="models-sub">为不同 AI 功能指定默认使用的模型。</small>
          </div>
        </div>
        <div class="models-select-list">
          <label v-for="item in requests" :key="item.task" class="model-select-row">
            <span>{{ item.title }}</span>
            <select :value="assignments[item.task] || 'cc-switch'" :disabled="busy" @change="changeAssignment(item.task, $event)">
              <option value="cc-switch">系统默认</option>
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
      <label>
        <span>显示名称</span>
        <input v-model="form.name" required maxlength="80" placeholder="例如：主力 GPT、本地 Ollama" />
      </label>
      <label>
        <span>服务商</span>
        <select v-model="form.provider" @change="providerChanged">
          <option>GPT</option>
          <option>DeepSeek</option>
          <option>兼容 API</option>
          <option>本地模型</option>
        </select>
      </label>
      <label>
        <span>模型名称</span>
        <input v-model="form.model" required maxlength="200" spellcheck="false" placeholder="例如：gpt-4.1、deepseek-chat" />
      </label>
      <label>
        <span>API 地址</span>
        <input
          v-model="form.endpoint"
          type="url"
          required
          maxlength="400"
          :readonly="!changeEndpoint"
          spellcheck="false"
          placeholder="https://example.com/v1/responses"
        />
        <small v-if="local" class="models-sub">本机直连地址需为 http://127.0.0.1:端口/v1/responses，不会访问云端。</small>
      </label>
      <label v-if="!local">
        <span>API 密钥</span>
        <input
          v-model="form.key"
          type="password"
          autocomplete="new-password"
          :required="!selected"
          maxlength="2560"
          :placeholder="selected ? '留空以沿用已保存的密钥' : '输入服务商提供的 API Key'"
        />
      </label>
      <p v-if="local" class="models-sub">本地模型无需 API 密钥，所有请求仅在本机完成。</p>
      <p v-else class="models-sub">API 密钥仅加密保存在 Windows 凭据管理器，不会写入资料库文件。</p>
      <div class="model-form-actions">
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
        <p v-if="error" class="settings-alert" role="alert">{{ error }}</p>
        <p v-if="message" class="settings-notice" role="status">{{ message }}</p>
        <template v-if="!editing">
          <section aria-labelledby="dialog-model-profiles-title">
            <div class="model-row">
              <h3 id="dialog-model-profiles-title">模型服务</h3>
              <button type="button" class="button button--primary" :disabled="busy" @click="configure()">添加模型</button>
            </div>
            <p v-if="!profiles.length" class="models-empty">尚未添加自定义模型，当前默认使用系统内置配置。</p>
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
          <section aria-labelledby="dialog-model-defaults-title">
            <h3 id="dialog-model-defaults-title">默认模型</h3>
            <div class="models-select-list">
              <label v-for="item in requests" :key="item.task" class="model-select-row">
                <span>{{ item.title }}</span>
                <select :value="assignments[item.task] || 'cc-switch'" :disabled="busy" @change="changeAssignment(item.task, $event)">
                  <option value="cc-switch">系统默认</option>
                  <option v-for="profile in profiles" :key="profile.id" :value="profile.id">{{ profile.name }}</option>
                </select>
              </label>
            </div>
          </section>
        </template>
        <form v-else class="model-fields" @submit.prevent="save">
          <label><span>显示名称</span><input v-model="form.name" required maxlength="80" /></label>
          <label>
            <span>服务商</span>
            <select v-model="form.provider" @change="providerChanged">
              <option>GPT</option>
              <option>DeepSeek</option>
              <option>兼容 API</option>
              <option>本地模型</option>
            </select>
          </label>
          <label><span>模型名称</span><input v-model="form.model" required maxlength="200" spellcheck="false" /></label>
          <label>
            <span>API 地址</span>
            <input v-model="form.endpoint" type="url" required maxlength="400" :readonly="!changeEndpoint" spellcheck="false" />
            <small v-if="local" class="models-sub">本机直连地址需为 http://127.0.0.1:端口/v1/responses。</small>
          </label>
          <label v-if="!local">
            <span>API 密钥</span>
            <input
              v-model="form.key"
              type="password"
              autocomplete="new-password"
              :required="!selected"
              maxlength="2560"
              :placeholder="selected ? '留空以沿用已保存的密钥' : ''"
            />
          </label>
          <p v-if="local" class="models-sub">本地模型无需 API 密钥。</p>
          <p v-else class="models-sub">密钥保存在 Windows 凭据管理器。</p>
          <div class="model-form-actions">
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
  gap: 12px;
}
.model-fields label {
  display: grid;
  gap: 5px;
}
.model-fields label > span {
  font-size: 12px;
  font-weight: 600;
  color: var(--text);
}
.model-fields input,
.model-fields select {
  width: 100%;
  min-width: 0;
  padding: 8px 11px;
  border: 1px solid var(--line);
  border-radius: 8px;
  background: var(--surface);
  color: var(--text);
  font-size: 13px;
}
.model-fields input[readonly] {
  opacity: 0.72;
  cursor: default;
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
