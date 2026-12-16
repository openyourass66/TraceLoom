<script setup lang="ts">
import { computed, nextTick, onBeforeUnmount, onMounted, ref, watch } from 'vue'
import ModelPicker from './ModelPicker.vue'
import RedactionToggle from './RedactionToggle.vue'
import {
  generateDuplicates,
  previewDuplicates,
  workspaceErrorText,
  type DuplicateItem,
  type DuplicatePreview,
  type DuplicateResult,
  type SummaryUsage,
} from './workspace'

const props = defineProps<{ entryId: string; version: number }>()
const emit = defineEmits<{ close: []; open: [id: string] }>()
void props.version

const dialog = ref<HTMLDialogElement | null>(null)
const closeButton = ref<HTMLButtonElement | null>(null)
const profileId = ref('')
const redact = ref(true)
const preview = ref<DuplicatePreview | null>(null)
const result = ref<DuplicateResult | null>(null)
const usage = ref<SummaryUsage | null>(null)
const previewLoading = ref(false)
const generating = ref(false)
const previewError = ref('')
const generateError = ref('')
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
const duplicates = computed<DuplicateItem[]>(() => result.value?.duplicates ?? [])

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
    DUPLICATE_SOURCE_UNAVAILABLE: '原文已不可用，请重新打开条目。',
    DUPLICATE_SOURCE_PRIVATE: '资料查重已拦截私密或高度私密原文。',
    DUPLICATE_SOURCE_EMPTY: '原文开头没有可发送的内容。',
    DUPLICATE_SOURCE_CHANGED: '原文已更新，请重新预览。',
    DUPLICATE_CANDIDATES_CHANGED: '候选资料在预览后发生变化，请重新预览。',
    DUPLICATE_PREVIEW_EXPIRED: '预览已失效，请重新预览。',
    DUPLICATE_INVALID_RESPONSE: '模型返回的查重结果不符合要求，请重新预览后再试。',
    SUMMARY_BUDGET_EXCEEDED: '可用额度不足，请在「文件 → 模型设置 → 预算与费用」核对限额。',
    SUMMARY_USAGE_UNAVAILABLE: '无法读取预算账本，请稍后重试。',
    SUMMARY_CLOUD_CONFIG_UNAVAILABLE: '所选模型配置不可用，请检查模型设置。',
    SUMMARY_CLOUD_CONFIG_CHANGED: '所选模型配置已变更，请重新预览并确认。',
    SUMMARY_CLOUD_AUTH: '服务商鉴权失败，请检查模型配置与 API 密钥。',
    SUMMARY_CLOUD_UNAVAILABLE: '暂时无法连接所选服务商，请稍后重试。',
    SUMMARY_CLOUD_REJECTED: '服务商拒绝了本次请求，请稍后重试。',
    SUMMARY_UNCERTAIN: '请求状态待核对，本次预留继续占用月度额度。',
    SUMMARY_FAILED: '资料查重失败，请重新预览。',
  }
  return messages[workspaceErrorText(error).trim()] ??
    (stage === 'preview' ? '无法生成查重预览，请重试。' : '资料查重失败，请重新预览。')
}

async function requestPreview(): Promise<void> {
  if (previewLoading.value || generating.value) return
  const ticket = ++previewRequest
  previewLoading.value = true
  previewError.value = ''
  generateError.value = ''
  preview.value = null
  result.value = null
  try {
    const next = await previewDuplicates({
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
  try {
    const next = await generateDuplicates({ preview_id: current.preview_id })
    if (ticket !== generateRequest) return
    result.value = next
    usage.value = next.usage
  } catch (error) {
    if (ticket === generateRequest) generateError.value = describeError(error, 'generate')
  } finally {
    if (ticket === generateRequest) generating.value = false
  }
}

function openEntry(id: string): void {
  emit('open', id)
  closeDialog()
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
      class="confirmation-dialog duplicate-dialog"
      aria-labelledby="duplicate-dialog-title"
      @close="emit('close')"
    >
      <header class="dialog__header">
        <h2 id="duplicate-dialog-title">资料查重</h2>
        <button ref="closeButton" type="button" class="button" :disabled="generating" @click="closeDialog">
          关闭
        </button>
      </header>

      <div class="duplicate-body">
        <ModelPicker v-model="profileId" task="duplicate_check" :disabled="busy" />
        <RedactionToggle v-model="redact" :disabled="busy" />
        <p class="duplicate-note" role="note">
          先在本地按标题找到最多 8 条可能重复的资料，再把当前条目与这些候选的标题、片段发送给模型判断；结果只在本窗口展示。
        </p>

        <p v-if="previewLoading" class="duplicate-status" role="status">正在准备查重预览…</p>
        <div v-else-if="previewError" class="duplicate-error" role="alert">
          <p>{{ previewError }}</p>
          <button type="button" class="button" :disabled="busy" @click="requestPreview">重新预览</button>
        </div>
        <template v-else-if="preview">
          <dl class="duplicate-facts">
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
          <p v-if="usage" class="duplicate-hint">
            本月可用 {{ formatUsd(usage.available) }} / 预算 {{ formatUsd(usage.monthly_limit) }}
          </p>
          <div class="duplicate-source">
            <p class="duplicate-source__label">当前资料</p>
            <p class="duplicate-source__title">{{ preview.title || '未命名条目' }}</p>
            <pre class="duplicate-source__excerpt">{{ preview.excerpt }}</pre>
          </div>
          <div class="duplicate-candidates">
            <p class="duplicate-source__label">本地候选 · {{ preview.candidates.length }} 条</p>
            <p v-if="!preview.candidates.length" class="duplicate-hint">
              没有找到标题相近的资料，不需要调用模型。
            </p>
            <ul v-else class="duplicate-list">
              <li v-for="candidate in preview.candidates" :key="candidate.entry_id">
                <p class="duplicate-list__title">{{ candidate.title || '未命名条目' }}</p>
                <p class="duplicate-list__excerpt">{{ candidate.excerpt }}</p>
              </li>
            </ul>
          </div>
          <p v-if="!preview.configured" class="duplicate-warning" role="alert">
            尚未配置可用的模型，请先在「文件 → 模型设置」中为「资料查重」选择模型。
          </p>
          <p v-else-if="insufficient" class="duplicate-warning" role="alert">
            可用额度不足，请在「文件 → 模型设置 → 预算与费用」核对每日和本月限额。
          </p>
          <p v-if="preview.configured && preview.candidates.length" class="duplicate-consent" role="note">
            仅点击下方确认按钮，才会把本预览中的当前资料和候选片段发送给所示服务商。
          </p>
        </template>

        <div v-if="generateError" class="duplicate-error" role="alert">
          <p>{{ generateError }}</p>
          <button type="button" class="button" :disabled="busy" @click="requestPreview">重新预览</button>
        </div>

        <section v-if="result" class="duplicate-result" aria-live="polite">
          <h3>查重结果</h3>
          <p v-if="!duplicates.length" class="duplicate-hint">
            在 {{ result.candidates }} 条本地候选中没有发现重复或高度重合的资料。
          </p>
          <ul v-else class="duplicate-findings">
            <li v-for="item in duplicates" :key="item.entry_id">
              <div class="duplicate-finding__head">
                <button type="button" class="linkish" @click="openEntry(item.entry_id)">
                  {{ item.title || '未命名条目' }}
                </button>
                <span class="duplicate-level" :data-level="item.level">
                  {{ item.level === 'exact' ? '几乎相同' : '高度重合' }}
                </span>
              </div>
              <p class="duplicate-finding__reason">{{ item.reason }}</p>
            </li>
          </ul>
        </section>
      </div>

      <footer class="duplicate-actions">
        <button
          v-if="!result"
          type="button"
          class="button button--primary"
          :disabled="!canGenerate || generating"
          :aria-busy="generating"
          @click="generate"
        >
          {{ generating ? '正在查重…' : '确认并发送' }}
        </button>
        <button v-else type="button" class="button" :disabled="busy" @click="closeDialog">
          完成
        </button>
      </footer>
    </dialog>
  </Teleport>
</template>

<style scoped>
.confirmation-dialog.duplicate-dialog {
  width: min(720px, calc(100vw - 2rem));
  max-height: calc(100dvh - 2rem);
}
.confirmation-dialog.duplicate-dialog[open] {
  display: flex;
  flex-direction: column;
}
.duplicate-dialog .dialog__header,
.duplicate-actions { flex: none; }
.duplicate-body {
  flex: 1;
  min-height: 0;
  overflow: auto;
  padding: 12px 16px;
  scrollbar-gutter: stable;
}
.duplicate-note {
  margin: 10px 0 12px;
  padding: 7px 10px;
  border: 1px solid var(--warning-line);
  border-radius: 4px;
  background: var(--warning-bg);
  color: var(--warning);
  font-size: 12px;
  line-height: 1.6;
}
.duplicate-status { margin: 0 0 10px; color: var(--muted); font-size: 13px; }
.duplicate-facts {
  display: grid;
  grid-template-columns: repeat(auto-fit, minmax(8rem, 1fr));
  gap: 5px;
  margin: 0 0 10px;
}
.duplicate-facts > div {
  padding: 6px 8px;
  border: 1px solid var(--line);
  border-radius: 4px;
  background: var(--sidebar);
}
.duplicate-facts dt { color: var(--muted); font-size: 12px; }
.duplicate-facts dd { margin: 2px 0 0; font-variant-numeric: tabular-nums; overflow-wrap: anywhere; }
.duplicate-hint { margin: 5px 0 0; color: var(--muted); font-size: 12px; overflow-wrap: anywhere; }
.duplicate-error {
  margin: 0 0 12px;
  padding: 8px 10px;
  border: 1px solid var(--error-line);
  border-radius: 4px;
  background: var(--error-bg);
}
.duplicate-error p { margin: 0 0 7px; overflow-wrap: anywhere; }
.duplicate-warning { margin: 8px 0 0; color: var(--warning); font-size: 13px; overflow-wrap: anywhere; }
.duplicate-consent {
  margin: 10px 0 0;
  padding: 7px 10px;
  border: 1px solid var(--warning-line);
  border-radius: 4px;
  background: var(--warning-bg);
  color: var(--warning);
  font-size: 12px;
  line-height: 1.6;
}
.duplicate-source { margin-top: 8px; }
.duplicate-source__label { margin: 0 0 3px; color: var(--muted); font-size: 12px; }
.duplicate-source__title { margin: 0 0 6px; font-weight: 600; overflow-wrap: anywhere; }
.duplicate-source__excerpt {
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
  max-height: 7rem;
}
.duplicate-candidates { margin-top: 10px; }
.duplicate-list { margin: 0; padding: 0; list-style: none; display: grid; gap: 6px; }
.duplicate-list li {
  padding: 7px 10px;
  border: 1px solid var(--line);
  border-radius: 4px;
  background: var(--sidebar);
}
.duplicate-list__title { margin: 0 0 3px; font-size: 13px; font-weight: 600; overflow-wrap: anywhere; }
.duplicate-list__excerpt {
  margin: 0;
  color: var(--muted);
  font-size: 12px;
  line-height: 1.5;
  max-height: 3.4em;
  overflow: hidden;
  overflow-wrap: anywhere;
}
.duplicate-result { margin-top: 14px; padding-top: 12px; border-top: 1px solid var(--line); }
.duplicate-result h3 { margin: 0 0 8px; font-size: 14px; font-weight: 650; }
.duplicate-findings { margin: 0; padding: 0; list-style: none; display: grid; gap: 8px; }
.duplicate-findings li {
  padding: 8px 10px;
  border: 1px solid var(--line);
  border-radius: 4px;
  background: var(--sidebar);
}
.duplicate-finding__head { display: flex; flex-wrap: wrap; align-items: center; gap: 8px; }
.linkish {
  padding: 0;
  border: none;
  background: none;
  color: var(--accent);
  font: inherit;
  font-weight: 600;
  text-align: left;
  overflow-wrap: anywhere;
  cursor: pointer;
}
.linkish:hover { text-decoration: underline; }
.duplicate-level {
  padding: 1px 7px;
  border-radius: 999px;
  font-size: 11px;
  border: 1px solid var(--line);
}
.duplicate-level[data-level='exact'] { border-color: var(--error-line); color: var(--error); background: var(--error-bg); }
.duplicate-level[data-level='near'] { border-color: var(--warning-line); color: var(--warning); background: var(--warning-bg); }
.duplicate-finding__reason { margin: 5px 0 0; color: var(--muted); font-size: 12px; line-height: 1.55; overflow-wrap: anywhere; }
.duplicate-actions {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  justify-content: flex-end;
  gap: 8px;
  padding: 10px 16px 12px;
  border-top: 1px solid var(--line);
}
@media (max-width: 560px) {
  .confirmation-dialog.duplicate-dialog {
    width: calc(100vw - 1rem);
    max-height: calc(100dvh - 1rem);
  }
  .duplicate-body { padding: 10px 12px; }
  .duplicate-actions { padding-inline: 12px; }
}
</style>