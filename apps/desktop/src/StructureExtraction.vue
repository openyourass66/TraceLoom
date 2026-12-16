<script setup lang="ts">
import { computed, nextTick, onBeforeUnmount, onMounted, ref, watch } from 'vue'
import ModelPicker from './ModelPicker.vue'
import RedactionToggle from './RedactionToggle.vue'
import {
  generateStructure,
  previewStructure,
  workspaceErrorText,
  type StructureEvent,
  type StructurePreview,
  type StructureResult,
  type SummaryUsage,
} from './workspace'

const props = defineProps<{ entryId: string; version: number }>()
const emit = defineEmits<{ close: [] }>()
void props.version

const dialog = ref<HTMLDialogElement | null>(null)
const closeButton = ref<HTMLButtonElement | null>(null)
const profileId = ref('')
const redact = ref(true)
const preview = ref<StructurePreview | null>(null)
const result = ref<StructureResult | null>(null)
const usage = ref<SummaryUsage | null>(null)
const previewLoading = ref(false)
const generating = ref(false)
const previewError = ref('')
const generateError = ref('')
const copied = ref(false)
let previewRequest = 0
let generateRequest = 0

const busy = computed(() => previewLoading.value || generating.value)
const insufficient = computed(
  () =>
    Boolean(
      preview.value?.preview_id &&
        usage.value &&
        usage.value.available < preview.value.estimated_points,
    ),
)
const canGenerate = computed(
  () =>
    Boolean(preview.value?.preview_id) &&
    preview.value?.configured === true &&
    !busy.value &&
    !insufficient.value,
)
const events = computed<StructureEvent[]>(() => result.value?.events ?? [])

function formatUsd(value: number): string {
  return new Intl.NumberFormat('zh-CN', {
    style: 'currency',
    currency: 'CNY',
    currencyDisplay: 'narrowSymbol',
    minimumFractionDigits: 2,
    maximumFractionDigits: 6,
  }).format(value / 1_000_000)
}

function endpointHost(endpoint?: string | null): string {
  if (!endpoint) return ''
  try {
    return new URL(endpoint).host
  } catch {
    return endpoint
  }
}

function describeError(error: unknown, stage: 'preview' | 'generate'): string {
  const messages: Record<string, string> = {
    EXTRACTION_SOURCE_UNAVAILABLE: '原文已不可用，请重新打开条目。',
    EXTRACTION_SOURCE_PRIVATE: '结构化提取已拦截私密或高度私密原文。',
    EXTRACTION_SOURCE_EMPTY: '原文开头没有可发送的内容。',
    EXTRACTION_SOURCE_CHANGED: '原文已更新，请重新预览。',
    EXTRACTION_PREVIEW_EXPIRED: '预览已失效，请重新预览。',
    EXTRACTION_INVALID_RESPONSE: '模型返回的结构不符合要求，请重新预览后再试。',
    SUMMARY_BUDGET_EXCEEDED: '可用额度不足，请在「文件 → 模型设置 → 预算与费用」核对限额。',
    SUMMARY_USAGE_UNAVAILABLE: '无法读取预算账本，请稍后重试。',
    SUMMARY_CLOUD_CONFIG_UNAVAILABLE: '所选模型配置不可用，请检查模型设置。',
    SUMMARY_CLOUD_CONFIG_CHANGED: '所选模型配置已变更，请重新预览并确认。',
    SUMMARY_CLOUD_AUTH: '服务商鉴权失败，请检查模型配置与 API 密钥。',
    SUMMARY_CLOUD_UNAVAILABLE: '暂时无法连接所选服务商，请稍后重试。',
    SUMMARY_CLOUD_REJECTED: '服务商拒绝了本次请求，请稍后重试。',
    SUMMARY_UNCERTAIN: '请求状态待核对，本次预留继续占用月度额度。',
    SUMMARY_FAILED: '结构化提取失败，请重新预览。',
  }
  return messages[workspaceErrorText(error).trim()] ??
    (stage === 'preview' ? '无法生成结构化预览，请重试。' : '结构化提取失败，请重新预览。')
}

async function requestPreview(): Promise<void> {
  if (previewLoading.value || generating.value) return
  const ticket = ++previewRequest
  previewLoading.value = true
  previewError.value = ''
  generateError.value = ''
  preview.value = null
  result.value = null
  copied.value = false
  try {
    const next = await previewStructure({
      entry_id: props.entryId,
      profile_id: profileId.value || undefined,
      redact: redact.value,
    })
    if (ticket !== previewRequest) return
    preview.value = next
    usage.value = next.usage
  } catch (error) {
    if (ticket === previewRequest) previewError.value = describeError(error, 'preview')
  } finally {
    if (ticket === previewRequest) previewLoading.value = false
  }
}

async function generate(): Promise<void> {
  const current = preview.value
  if (!current?.preview_id || !canGenerate.value) return
  const ticket = ++generateRequest
  generating.value = true
  generateError.value = ''
  copied.value = false
  try {
    const next = await generateStructure({ preview_id: current.preview_id })
    if (ticket !== generateRequest) return
    result.value = next
    usage.value = next.usage
  } catch (error) {
    if (ticket === generateRequest) generateError.value = describeError(error, 'generate')
  } finally {
    if (ticket === generateRequest) generating.value = false
  }
}

async function copyResult(): Promise<void> {
  const current = result.value
  if (!current) return
  const lines: string[] = []
  if (current.people.length) lines.push(`人物：${current.people.join('、')}`)
  if (current.places.length) lines.push(`地点：${current.places.join('、')}`)
  for (const event of current.events) {
    lines.push(`事件：${event.date ? `${event.date} ` : ''}${event.text}`)
  }
  if (current.tasks.length) {
    for (const task of current.tasks) lines.push(`待办：${task}`)
  }
  try {
    await navigator.clipboard.writeText(lines.join('\n'))
    copied.value = true
  } catch {
    copied.value = false
  }
}

function closeDialog(): void {
  dialog.value?.close()
}

watch([profileId, redact], () => {
  // Invalidate the pending preview so an older choice cannot be confirmed.
  previewRequest += 1
  previewLoading.value = false
  void requestPreview()
})

onMounted(() => {
  dialog.value?.showModal()
  void nextTick(() => closeButton.value?.focus())
  void requestPreview()
})

onBeforeUnmount(() => {
  previewRequest += 1
  generateRequest += 1
})
</script>

<template>
  <Teleport to="body">
    <dialog
      ref="dialog"
      class="confirmation-dialog structure-dialog"
      aria-labelledby="structure-dialog-title"
      @close="emit('close')"
    >
      <header class="dialog__header">
        <h2 id="structure-dialog-title">结构化提取</h2>
        <button ref="closeButton" type="button" class="button" :disabled="generating" @click="closeDialog">
          关闭
        </button>
      </header>

      <div class="structure-body">
        <ModelPicker v-model="profileId" task="extraction" :disabled="busy" />
        <RedactionToggle v-model="redact" :disabled="busy" />
        <p class="structure-note" role="note">
          发送标题和前 4,000 个字符，抽取人物、事件、地点与待办；结果只在本窗口展示，不会写入资料库。
        </p>

        <p v-if="previewLoading" class="structure-status" role="status">正在准备结构化预览…</p>
        <div v-else-if="previewError" class="structure-error" role="alert">
          <p>{{ previewError }}</p>
          <button type="button" class="button" :disabled="busy" @click="requestPreview">重新预览</button>
        </div>
        <template v-else-if="preview">
          <dl class="structure-facts">
            <div>
              <dt>服务</dt>
              <dd>{{ preview.provider || '未配置' }}</dd>
            </div>
            <div>
              <dt>模型</dt>
              <dd>{{ preview.model || '未提供' }}</dd>
            </div>
            <div>
              <dt>目标域名</dt>
              <dd>{{ endpointHost(preview.endpoint) || '未提供' }}</dd>
            </div>
            <div>
              <dt>费用预留上限</dt>
              <dd>{{ formatUsd(preview.estimated_points) }}</dd>
            </div>
          </dl>
          <p v-if="usage" class="structure-hint">
            本月可用 {{ formatUsd(usage.available) }} / 预算 {{ formatUsd(usage.monthly_limit) }}
          </p>
          <div class="structure-source">
            <p class="structure-source__label">将发送的标题</p>
            <p class="structure-source__title">{{ preview.title || '未命名条目' }}</p>
            <p class="structure-source__label">将发送的精确片段</p>
            <pre class="structure-source__excerpt">{{ preview.excerpt }}</pre>
          </div>
          <p v-if="!preview.configured" class="structure-warning" role="alert">
            尚未配置可用的模型，请先在「文件 → 模型设置」中为「结构化提取」选择模型。
          </p>
          <p v-else-if="insufficient" class="structure-warning" role="alert">
            可用额度不足，请在「文件 → 模型设置 → 预算与费用」核对每日和本月限额。
          </p>
          <p v-if="preview.configured" class="structure-consent" role="note">
            仅点击下方确认按钮，才会把本预览中的标题和片段发送给所示服务商。
          </p>
        </template>

        <div v-if="generateError" class="structure-error" role="alert">
          <p>{{ generateError }}</p>
          <button type="button" class="button" :disabled="busy" @click="requestPreview">重新预览</button>
        </div>

        <section v-if="result" class="structure-result" aria-live="polite">
          <h3>提取结果</h3>
          <div class="structure-group">
            <h4>人物</h4>
            <p v-if="!result.people.length" class="structure-hint">未识别出人物。</p>
            <ul v-else class="structure-tags">
              <li v-for="person in result.people" :key="person">{{ person }}</li>
            </ul>
          </div>
          <div class="structure-group">
            <h4>地点</h4>
            <p v-if="!result.places.length" class="structure-hint">未识别出地点。</p>
            <ul v-else class="structure-tags">
              <li v-for="place in result.places" :key="place">{{ place }}</li>
            </ul>
          </div>
          <div class="structure-group">
            <h4>事件</h4>
            <p v-if="!events.length" class="structure-hint">未识别出事件。</p>
            <ul v-else class="structure-list">
              <li v-for="(event, index) in events" :key="index">
                <span v-if="event.date" class="structure-date">{{ event.date }}</span>
                {{ event.text }}
              </li>
            </ul>
          </div>
          <div class="structure-group">
            <h4>待办</h4>
            <p v-if="!result.tasks.length" class="structure-hint">未识别出待办。</p>
            <ul v-else class="structure-list">
              <li v-for="task in result.tasks" :key="task">{{ task }}</li>
            </ul>
          </div>
        </section>
      </div>

      <footer class="structure-actions">
        <span v-if="copied" class="structure-hint" role="status">已复制。</span>
        <button v-if="result" type="button" class="button" :disabled="busy" @click="copyResult">
          复制结果
        </button>
        <button
          v-else
          type="button"
          class="button button--primary"
          :disabled="!canGenerate || generating"
          :aria-busy="generating"
          @click="generate"
        >
          {{ generating ? '正在提取…' : '确认并发送' }}
        </button>
      </footer>
    </dialog>
  </Teleport>
</template>

<style scoped>
.confirmation-dialog.structure-dialog {
  width: min(720px, calc(100vw - 2rem));
  max-height: calc(100dvh - 2rem);
}
.confirmation-dialog.structure-dialog[open] {
  display: flex;
  flex-direction: column;
}
.structure-dialog .dialog__header,
.structure-actions { flex: none; }
.structure-body {
  flex: 1;
  min-height: 0;
  overflow: auto;
  padding: 12px 16px;
  scrollbar-gutter: stable;
}
.structure-note {
  margin: 10px 0 12px;
  padding: 7px 10px;
  border: 1px solid var(--warning-line);
  border-radius: 4px;
  background: var(--warning-bg);
  color: var(--warning);
  font-size: 12px;
  line-height: 1.6;
}
.structure-status { margin: 0 0 10px; color: var(--muted); font-size: 13px; }
.structure-facts {
  display: grid;
  grid-template-columns: repeat(auto-fit, minmax(8rem, 1fr));
  gap: 5px;
  margin: 0 0 10px;
}
.structure-facts > div {
  padding: 6px 8px;
  border: 1px solid var(--line);
  border-radius: 4px;
  background: var(--sidebar);
}
.structure-facts dt { color: var(--muted); font-size: 12px; }
.structure-facts dd { margin: 2px 0 0; font-variant-numeric: tabular-nums; overflow-wrap: anywhere; }
.structure-hint { margin: 5px 0 0; color: var(--muted); font-size: 12px; overflow-wrap: anywhere; }
.structure-error {
  margin: 0 0 12px;
  padding: 8px 10px;
  border: 1px solid var(--error-line);
  border-radius: 4px;
  background: var(--error-bg);
}
.structure-error p { margin: 0 0 7px; overflow-wrap: anywhere; }
.structure-warning { margin: 8px 0 0; color: var(--warning); font-size: 13px; overflow-wrap: anywhere; }
.structure-consent {
  margin: 10px 0 0;
  padding: 7px 10px;
  border: 1px solid var(--warning-line);
  border-radius: 4px;
  background: var(--warning-bg);
  color: var(--warning);
  font-size: 12px;
  line-height: 1.6;
}
.structure-source { margin-top: 8px; }
.structure-source__label { margin: 0 0 3px; color: var(--muted); font-size: 12px; }
.structure-source__title { margin: 0 0 7px; font-weight: 600; overflow-wrap: anywhere; }
.structure-source__excerpt {
  margin: 0 0 8px;
  padding: 8px 10px;
  border: 1px solid var(--line);
  border-radius: 4px;
  background: var(--chrome);
  font: inherit;
  font-size: 13px;
  line-height: 1.6;
  white-space: pre-wrap;
  overflow-wrap: anywhere;
  overflow: auto;
  max-height: 9rem;
}
.structure-result { margin-top: 14px; padding-top: 12px; border-top: 1px solid var(--line); }
.structure-result h3 { margin: 0 0 8px; font-size: 14px; font-weight: 650; }
.structure-group { margin-bottom: 12px; }
.structure-group h4 { margin: 0 0 5px; color: var(--muted); font-size: 12px; font-weight: 600; }
.structure-tags {
  display: flex;
  flex-wrap: wrap;
  gap: 5px;
  margin: 0;
  padding: 0;
  list-style: none;
}
.structure-tags li {
  padding: 2px 8px;
  border: 1px solid var(--line);
  border-radius: 999px;
  background: var(--sidebar);
  font-size: 12px;
  overflow-wrap: anywhere;
}
.structure-list { margin: 0; padding-left: 18px; font-size: 13px; line-height: 1.7; overflow-wrap: anywhere; }
.structure-date {
  margin-right: 6px;
  padding: 0 5px;
  border-radius: 3px;
  background: var(--active);
  color: var(--accent);
  font-variant-numeric: tabular-nums;
  font-size: 12px;
}
.structure-actions {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  justify-content: flex-end;
  gap: 8px;
  padding: 10px 16px 12px;
  border-top: 1px solid var(--line);
}
@media (max-width: 560px) {
  .confirmation-dialog.structure-dialog {
    width: calc(100vw - 1rem);
    max-height: calc(100dvh - 1rem);
  }
  .structure-body { padding: 10px 12px; }
  .structure-actions { padding-inline: 12px; }
}
</style>