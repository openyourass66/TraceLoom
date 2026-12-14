<script setup lang="ts">
import { useWorkspacePage } from './workspacePage'
import { computed, nextTick, onBeforeUnmount, onMounted, ref, watch } from 'vue'
import OnlineSources from './OnlineSources.vue'
import NavIcon from './NavIcon.vue'
import { readAssistantPreferences } from './assistantPreferences'
import {
  chatCancel,
  chatDelete,
  chatGenerate,
  chatList,
  chatPreview,
  chatProgress,
  chatRead,
  chatSaveNote,
  type ChatMode,
  type ChatPreview,
  type ChatThread,
  type ChatThreadSummary,
  type ChatTurn,
} from './chat'
import {
  getModelSettings,
  queueMemory,
  workspaceErrorText,
  type MemorySource,
  type ModelSettings,
  type QuestionSource,
} from './workspace'

type AssistantPresentation = 'page' | 'dock'
type AssistantScope = 'current' | 'journal' | 'knowledge' | 'plain'

const props = defineProps<{
  presentation?: AssistantPresentation
  initialScope?: AssistantScope
  initialQuestion?: string
  currentContentTitle?: string
  currentContentId?: string
  currentContentKind?: 'journal' | 'note' | 'memory'
}>()

const emit = defineEmits<{
  questions: []
  close: []
  'open-source': [source: { entry_id: string; version: number }]
  saved: []
}>()

const QUESTION_LIMIT = 500
const KEYWORD_LIMIT = 128
const PREVIEW_TTL_MS = 300_000
const MEMORY_FRAGMENT_LIMIT = 2_000
const TITLE_LIMIT = 300
const USD_MICRO_UNIT = 1_000_000

interface SavedNote {
  id: string
  version: number
  title: string
  body: string
}

const showPage = useWorkspacePage('assistant')
const dialog = ref<HTMLDialogElement | null>(null)
const sourceDialog = ref<HTMLDialogElement | null>(null)
const confirmSection = ref<HTMLElement | null>(null)
const questionInput = ref<HTMLTextAreaElement | null>(null)
const preferences = readAssistantPreferences()

const scope = ref<AssistantScope>(
  props.initialScope ?? (props.currentContentTitle ? 'current' : 'knowledge'),
)
const mode = ref<ChatMode>(scope.value === 'plain' ? 'plain' : 'library')
const threads = ref<ChatThreadSummary[]>([])
const threadsLoading = ref(false)
const threadsError = ref('')
const listNotice = ref('')
const activeThreadId = ref<string | null>(null)
const activeThread = ref<ChatThread | null>(null)
const threadLoading = ref(false)
const threadError = ref('')

const question = ref(props.initialQuestion ?? '')
const keywords = ref(scope.value === 'current' ? (props.currentContentTitle ?? '') : '')
const webIds = ref<string[]>([])
const webSession = ref(0)
function resetOnline() {
  webIds.value = []
  webSession.value++
}
const includeHistory = ref(preferences.includeHistory)
const stream = ref(preferences.stream)
const redact = ref(preferences.redact)
const profileId = ref('')
const modelSettings = ref<ModelSettings | null>(null)
const preview = ref<ChatPreview | null>(null)
const previewCreatedAt = ref<number | null>(null)
const now = ref(Date.now())
const selectedIds = ref<string[]>([])
const previewLoading = ref(false)
const previewError = ref('')
const questionError = ref('')
const generating = ref(false)
const generateError = ref('')
const progressText = ref('')

const deleteTargetId = ref<string | null>(null)
const deleting = ref(false)
const deleteError = ref('')

const saveBusyKey = ref<string | null>(null)
const saveErrors = ref<Record<string, string>>({})
const savedNotes = ref<Record<string, SavedNote>>({})
const queueStart = ref<Record<string, string>>({})
const queueEnd = ref<Record<string, string>>({})
const queueBusyKey = ref<string | null>(null)
const queueErrors = ref<Record<string, string>>({})
const queueNotices = ref<Record<string, string>>({})

let threadsRequest = 0
let threadRequest = 0
let previewRequest = 0
let generateRequest = 0
let deleteRequest = 0
let noteRequest = 0
let queueRequest = 0
let ticker: ReturnType<typeof setInterval> | undefined
let progressTimer: ReturnType<typeof setTimeout> | undefined
let progressStopped = true

const questionLength = computed(() => Array.from(question.value.trim()).length)
const keywordLength = computed(() => Array.from(keywords.value.trim()).length)
const showQuestionGuide = computed(() => questionLength.value > 0 || Boolean(questionError.value))
const promptSuggestions = computed(() => {
  if (mode.value === 'plain') {
    return ['帮我把这个想法整理成三步。', '指出这个计划里最不确定的部分。', '给我一个更具体的行动建议。']
  }
  if (scope.value === 'current') {
    return ['总结当前内容的关键线索。', '找出与这里相关的旧记录。', '指出我可能忽略的变化。']
  }
  return ['最近一周我在关注什么？', '找出和某个项目有关的记录。', '我以前有过哪些相似想法？']
})
const busy = computed(() =>
  threadLoading.value ||
  previewLoading.value ||
  generating.value ||
  deleting.value ||
  Boolean(saveBusyKey.value) ||
  Boolean(queueBusyKey.value),
)
const modeThreads = computed(() => threads.value.filter((thread) => thread.mode === mode.value))
const currentThread = computed(() =>
  activeThread.value && activeThread.value.mode === mode.value ? activeThread.value : null,
)
const turns = computed(() => currentThread.value?.turns ?? [])
const blocked = computed(() => turns.value.some((turn) => turn.blocked))
const previewSources = computed(() =>
  (preview.value?.sources ?? []).filter((source) => !source.private),
)
const selectedCount = computed(
  () => previewSources.value.filter((source) => selectedIds.value.includes(source.id)).length,
)
const budgetShort = computed(() =>
  Boolean(
    preview.value?.usage &&
    preview.value.usage.available < preview.value.estimated_points,
  ),
)
const previewExpired = computed(
  () =>
    previewCreatedAt.value !== null &&
    now.value - previewCreatedAt.value > PREVIEW_TTL_MS,
)
const canSend = computed(() => {
  const current = preview.value
  if (!current || !current.preview_id || !current.configured) return false
  if (previewExpired.value || !current.usage) return false
  if (current.usage.available < current.estimated_points) return false
  if (mode.value === 'library' && selectedCount.value === 0) return false
  return !busy.value
})
const fallbackProfile = computed(() => {
  const settings = modelSettings.value
  const id = settings?.fallbacks?.question
  if (!settings || !id || id === (profileId.value || settings.assignments.question)) return null
  return settings.profiles.find(profile => profile.id === id) ?? null
})
const sendBlocker = computed(() => {
  const current = preview.value
  if (!current) return ''
  if (previewExpired.value) return '发送预览已过期，请返回修改后重新发送。'
  if (!current.usage) return '无法读取云端预算，暂不能发送。请稍后重试。'
  if (!current.configured) return '未检测到可用模型配置，无法发送。请检查模型设置或 CC Switch。'
  if (mode.value === 'library' && !previewSources.value.length) return '没有找到可供引用的普通来源，请返回修改后重试。'
  if (!current.preview_id) return '尚未形成可发送的预览，请返回修改后重试。'
  if (budgetShort.value) return '可用额度不足，请在设置 → 模型与预算中核对限额。'
  if (mode.value === 'library' && selectedCount.value === 0) return '请至少勾选一条原文片段。'
  return ''
})
const pendingDelete = computed(() =>
  modeThreads.value.find((thread) => thread.id === deleteTargetId.value) ?? null,
)
const activeThreadSummary = computed(() =>
  threads.value.find((thread) => thread.id === activeThreadId.value) ?? null,
)
const retrievalKind = computed<'journal' | 'note' | undefined>(() => {
  if (scope.value === 'journal') return 'journal'
  if (scope.value === 'knowledge') return 'note'
  if (scope.value === 'current' && (props.currentContentKind === 'journal' || props.currentContentKind === 'note')) {
    return props.currentContentKind
  }
  return undefined
})

function formatUsd(value: number): string {
  return new Intl.NumberFormat('zh-CN', {
    style: 'currency',
    currency: 'USD',
    currencyDisplay: 'narrowSymbol',
    minimumFractionDigits: 2,
    maximumFractionDigits: 6,
  }).format(value / USD_MICRO_UNIT)
}

function formatDateTime(value: string): string {
  const date = new Date(value)
  if (Number.isNaN(date.getTime())) return value
  return new Intl.DateTimeFormat('zh-CN', {
    dateStyle: 'short',
    timeStyle: 'short',
  }).format(date)
}

function recordedDay(source: QuestionSource): string {
  const date = new Date(source.recorded_at)
  if (Number.isNaN(date.getTime())) return source.recorded_at
  return new Intl.DateTimeFormat('zh-CN', { dateStyle: 'short' }).format(date)
}

function describeChatError(
  error: unknown,
  stage: 'list' | 'read' | 'preview' | 'generate' | 'delete' | 'note' | 'queue',
): string {
  const messages: Record<string, string> = {
    CHAT_THREAD_NOT_FOUND: '对话已删除或不可用，请刷新历史。',
    CHAT_THREAD_BLOCKED: '这段对话引用的原文已改版、删除、遗忘或隐私收紧，不能继续。',
    CHAT_THREAD_CHANGED: '对话已在别处更新，请刷新历史后重新预览。',
    CHAT_THREAD_INVALID: '对话数据异常，请刷新历史。',
    CHAT_TURN_NOT_FOUND: '这轮回答已不存在，请刷新对话。',
    CHAT_NOTE_EMPTY: '这轮回答没有可保存的内容。',
    CHAT_MODE_MISMATCH: '对话模式与当前模式不一致，请刷新历史。',
    ONLINE_SOURCE_EXPIRED: '联网参考已过期，请重新搜索并勾选。',
    CHAT_PREVIEW_EXPIRED: '发送预览已失效，请重新生成预览。',
    CHAT_PREVIEW_INVALID: '发送预览无效，请重新生成预览。',
    CHAT_STREAM_NOT_ALLOWED: '资料库对话不能使用流式输出。',
    CHAT_SOURCE_NOT_ALLOWED: '普通对话不能携带资料库来源。',
    CHAT_SOURCE_CHANGED: '引用原文已更新，请重新预览并核对来源。',
    CHAT_SOURCE_PRIVATE: '资料库对话只能使用普通来源，已拦截私密原文。',
    CHAT_SOURCE_UNAVAILABLE: '部分引用来源已不可用，请重新预览。',
    CHAT_SELECTION_INVALID: '所选引用无效，请重新预览。',
    QUESTION_SELECTION_INVALID: '所选引用无效，请重新预览。',
    CHAT_CITATION_INVALID: '回答引用了未发送的来源，已拒绝展示。',
    CHAT_INVALID_RESPONSE: '回答格式无法识别，已拒绝展示。',
    QUESTION_SOURCE_CHANGED: '引用原文已更新，请重新预览并核对来源。',
    QUESTION_SOURCE_PRIVATE: '资料库对话只能使用普通来源，已拦截私密原文。',
    QUESTION_SOURCE_UNAVAILABLE: '部分引用来源已不可用，请重新预览。',
    QUESTION_PREVIEW_EXPIRED: '发送预览已失效，请重新生成预览。',
    SUMMARY_BUDGET_EXCEEDED: '可用额度不足，请在「文件 → 模型设置 → 预算与费用」核对限额后重新预览。',
    SUMMARY_BUDGET_INVALID: '美元预算无效，请检查预算设置。',
    SUMMARY_PREVIEW_EXPIRED: '发送预览已失效，请重新生成预览。',
    SUMMARY_BUSY: '上一笔云端请求仍在处理中，请稍后重新预览。',
    SUMMARY_UNCERTAIN: '云端请求状态待核对，本次预留继续占用额度。',
    SUMMARY_CLOUD_UNCERTAIN: '云端请求状态待核对，本次预留继续占用额度。',
    SUMMARY_USAGE_UNAVAILABLE: '无法读取美元额度账本，请稍后重试。',
    SUMMARY_CLOUD_CONFIG_UNAVAILABLE: '未检测到可用模型配置，请检查模型设置或 CC Switch。',
    SUMMARY_CLOUD_CONFIG_CHANGED: '模型配置已变更，请重新预览并确认。',
    SUMMARY_CLOUD_AUTH: '服务商鉴权失败，请检查模型配置与 API 密钥。',
    SUMMARY_CLOUD_UNAVAILABLE: '暂时无法连接所选服务商，请稍后重新预览。',
    SUMMARY_CLOUD_REJECTED: '服务商拒绝了本次请求，请稍后重新预览。',
    SUMMARY_CLOUD_NO_TEXT: '服务商未返回有效回答；本次用量已结算，请重新预览。',
    CLOUD_AUDIT_UNAVAILABLE: '无法写入本机发送记录，请检查资料库后重试。',
    SUMMARY_FAILED: '云端请求失败，请重新预览后再试。',
    SOURCE_CHANGED: '已保存的笔记已在别处更新，请重新保存后再加入待审核记忆。',
    SOURCE_UNAVAILABLE: '已保存的笔记已不可用，请重新保存。',
    SOURCE_RANGE_INVALID: '片段范围无效，请按 Unicode 字符数重新填写。',
    SOURCE_DUPLICATE: '同一条原文片段只能加入一次。',
    CANDIDATE_INVALID_RANGE: '片段范围无效，请按 Unicode 字符数重新填写。',
    MEMORY_TYPE_REQUIRED: '加入待审核记忆时需要选择记忆类型。',
    REVIEW_UNAVAILABLE: '待审核记录已不可用，请重新提交。',
  }
  const text = workspaceErrorText(error).trim()
  if (stage === 'note' && text.includes('CHAT_THREAD_BLOCKED')) {
    return '来源原文已改版、删除、遗忘或隐私收紧，无法保存笔记。请刷新对话并重新核对来源。'
  }
  if (messages[text]) return messages[text]
  for (const [code, message] of Object.entries(messages)) {
    if (text.includes(code)) return message
  }
  const fallback = {
    list: '无法读取对话历史，请重试。',
    read: '无法读取此对话，请重试。',
    preview: '无法生成发送预览，请重试。',
    generate: '发送失败，请重新生成预览后再试。',
    delete: '无法删除对话，请重试。',
    note: '无法保存私人笔记，请重试。',
    queue: '无法加入待审核记忆，请重试。',
  }
  return fallback[stage]
}

function stopProgress(): void {
  progressStopped = true
  if (progressTimer !== undefined) {
    clearTimeout(progressTimer)
    progressTimer = undefined
  }
}

function pollProgress(previewId: string, ticket: number): void {
  stopProgress()
  progressStopped = false
  const poll = async (): Promise<void> => {
    if (progressStopped || ticket !== generateRequest) return
    try {
      const next = await chatProgress(previewId)
      if (progressStopped || ticket !== generateRequest) return
      if (next.text) progressText.value = next.text
    } catch {
      // Progress is best-effort; the final generate response remains authoritative.
    }
    if (!progressStopped && ticket === generateRequest) {
      progressTimer = setTimeout(poll, 200)
    }
  }
  progressTimer = setTimeout(poll, 200)
}

function discardPreview(): void {
  const previewId = preview.value?.preview_id
  preview.value = null
  previewCreatedAt.value = null
  selectedIds.value = []
  if (previewId) void chatCancel(previewId).catch(() => undefined)
}

function resetTurnActions(): void {
  saveBusyKey.value = null
  saveErrors.value = {}
  savedNotes.value = {}
  queueStart.value = {}
  queueEnd.value = {}
  queueBusyKey.value = null
  queueErrors.value = {}
  queueNotices.value = {}
}

function resetConversation(): void {
  resetOnline()
  previewRequest += 1
  generateRequest += 1
  threadRequest += 1
  noteRequest += 1
  queueRequest += 1
  stopProgress()
  discardPreview()
  activeThreadId.value = null
  activeThread.value = null
  threadLoading.value = false
  threadError.value = ''
  question.value = ''
  keywords.value = ''
  previewLoading.value = false
  previewError.value = ''
  questionError.value = ''
  generateError.value = ''
  progressText.value = ''
  listNotice.value = ''
  deleteTargetId.value = null
  deleteError.value = ''
  resetTurnActions()
  void nextTick(() => questionInput.value?.focus())
}

async function loadThreads(): Promise<void> {
  const ticket = ++threadsRequest
  threadsLoading.value = true
  threadsError.value = ''
  try {
    const next = await chatList()
    if (ticket !== threadsRequest) return
    threads.value = next.threads
  } catch (error) {
    if (ticket === threadsRequest) {
      threadsError.value = describeChatError(error, 'list')
    }
  } finally {
    if (ticket === threadsRequest) threadsLoading.value = false
  }
}

async function loadThread(id: string): Promise<void> {
  const ticket = ++threadRequest
  threadLoading.value = true
  threadError.value = ''
  activeThread.value = null
  try {
    const next = await chatRead(id)
    if (ticket !== threadRequest) return
    if (next.mode !== mode.value) {
      activeThreadId.value = null
      threadError.value = '服务返回的对话模式与当前模式不一致，请刷新历史后重试。'
      return
    }
    activeThreadId.value = next.id
    activeThread.value = next
  } catch (error) {
    if (ticket === threadRequest) {
      threadError.value = describeChatError(error, 'read')
    }
  } finally {
    if (ticket === threadRequest) threadLoading.value = false
  }
}

function changeMode(next: ChatMode): void {
  if (busy.value || next === mode.value) return
  mode.value = next
  resetConversation()
  void loadThreads()
}

function changeScope(next: AssistantScope): void {
  if (busy.value) return
  scope.value = next
  const nextMode: ChatMode = next === 'plain' ? 'plain' : 'library'
  keywords.value = next === 'current' ? (props.currentContentTitle ?? '') : ''
  if (nextMode !== mode.value) {
    changeMode(nextMode)
    return
  }
  resetConversation()
}

function newConversation(): void {
  if (busy.value) return
  resetConversation()
}

async function openThread(thread: ChatThreadSummary): Promise<void> {
  if (busy.value || thread.mode !== mode.value) return
  resetConversation()
  activeThreadId.value = thread.id
  await loadThread(thread.id)
  void nextTick(() => questionInput.value?.focus())
}

function selectThread(event: Event): void {
  const id = (event.target as HTMLSelectElement).value
  if (!id) {
    newConversation()
    return
  }
  if (id === activeThreadId.value) return
  const thread = modeThreads.value.find((item) => item.id === id)
  if (thread) void openThread(thread)
}

async function retryThread(): Promise<void> {
  const id = activeThreadId.value
  if (!id || busy.value) return
  await loadThread(id)
}

function askDelete(thread: ChatThreadSummary): void {
  if (busy.value) return
  deleteTargetId.value = thread.id
  deleteError.value = ''
}

function dismissDelete(): void {
  if (deleting.value) return
  deleteTargetId.value = null
  deleteError.value = ''
}

async function confirmDelete(): Promise<void> {
  const id = deleteTargetId.value
  if (!id || deleting.value) return
  const ticket = ++deleteRequest
  deleting.value = true
  deleteError.value = ''
  try {
    await chatDelete(id)
    if (ticket !== deleteRequest) return
    threads.value = threads.value.filter((thread) => thread.id !== id)
    if (activeThreadId.value === id) resetConversation()
    deleteTargetId.value = null
    listNotice.value = '对话已删除；云端发送审计记录仍保留。'
  } catch (error) {
    if (ticket === deleteRequest) {
      deleteError.value = describeChatError(error, 'delete')
    }
  } finally {
    if (ticket === deleteRequest) deleting.value = false
  }
}

async function requestPreview(): Promise<void> {
  if (busy.value || blocked.value) return
  const text = question.value.trim()
  const textLength = Array.from(text).length
  if (textLength === 0) {
    questionError.value = '请输入问题。'
    void nextTick(() => questionInput.value?.focus())
    return
  }
  if (textLength > QUESTION_LIMIT) {
    questionError.value = `问题不能超过 ${QUESTION_LIMIT} 字。`
    void nextTick(() => questionInput.value?.focus())
    return
  }
  if (mode.value === 'library' && keywordLength.value > KEYWORD_LIMIT) {
    questionError.value = `关键词不能超过 ${KEYWORD_LIMIT} 字。`
    return
  }

  questionError.value = ''
  previewError.value = ''
  generateError.value = ''
  progressText.value = ''
  discardPreview()
  const ticket = ++previewRequest
  previewLoading.value = true
  try {
    const next = await chatPreview({
      mode: mode.value,
      ...(activeThreadId.value ? { id: activeThreadId.value } : {}),
      question: text,
      web_ids: webIds.value,
      keywords: mode.value === 'library' ? keywords.value.trim() : '',
      ...(mode.value === 'library' && retrievalKind.value ? { kind: retrievalKind.value } : {}),
      ...(mode.value === 'library' && scope.value === 'current' && props.currentContentId
        ? { entry_id: props.currentContentId }
        : {}),
      ...(profileId.value ? { profile_id: profileId.value } : {}),
      redact: redact.value,
      history: includeHistory.value,
    })
    if (ticket !== previewRequest) {
      if (next.preview_id) void chatCancel(next.preview_id).catch(() => undefined)
      return
    }
    preview.value = next
    previewCreatedAt.value = next.preview_id ? Date.now() : null
    now.value = Date.now()
    selectedIds.value = next.sources
      .filter((source) => !source.private)
      .map((source) => source.id)
    void nextTick(() => confirmSection.value?.focus())
  } catch (error) {
    if (ticket === previewRequest) {
      previewError.value = describeChatError(error, 'preview')
      const code = workspaceErrorText(error)
      if (
        activeThreadId.value &&
        (code.includes('CHAT_THREAD_BLOCKED') || code.includes('CHAT_THREAD_CHANGED'))
      ) {
        void loadThread(activeThreadId.value)
      }
    }
  } finally {
    if (ticket === previewRequest) previewLoading.value = false
  }
}

function openSources(): void {
  if (busy.value || sourceDialog.value?.open) return
  sourceDialog.value?.showModal()
}

function closeSources(): void {
  sourceDialog.value?.close()
}

function cancelPreview(): void {
  if (generating.value) return
  discardPreview()
  previewError.value = ''
  generateError.value = ''
  void nextTick(() => questionInput.value?.focus())
}

function useFallbackModel(): void {
  const fallback = fallbackProfile.value
  if (!fallback || busy.value) return
  profileId.value = fallback.id
  void requestPreview()
}

async function sendTurn(): Promise<void> {
  const current = preview.value
  if (!canSend.value || !current?.preview_id) return
  const sourceIds = mode.value === 'library'
    ? previewSources.value
      .filter((source) => selectedIds.value.includes(source.id))
      .map((source) => source.id)
    : []
  if (mode.value === 'library' && sourceIds.length === 0) return

  const ticket = ++generateRequest
  generating.value = true
  generateError.value = ''
  progressText.value = mode.value === 'plain' && stream.value
    ? '正在等待模型返回…'
    : ''
  if (mode.value === 'plain' && stream.value) pollProgress(current.preview_id, ticket)
  try {
    const next = await chatGenerate(
      current.preview_id,
      sourceIds,
      mode.value === 'plain' && stream.value,
    )
    if (ticket !== generateRequest) return
    activeThreadId.value = next.id
    activeThread.value = next
    threadError.value = ''
    discardPreview()
    resetOnline()
    question.value = ''
    keywords.value = ''
    previewError.value = ''
    generateError.value = ''
    progressText.value = ''
    void loadThreads()
    void nextTick(() => questionInput.value?.focus())
  } catch (error) {
    if (ticket === generateRequest) {
      generateError.value = describeChatError(error, 'generate')
      discardPreview()
      progressText.value = ''
      void loadThreads()
      const code = workspaceErrorText(error)
      if (
        activeThreadId.value &&
        (code.includes('CHAT_THREAD_BLOCKED') || code.includes('CHAT_THREAD_CHANGED'))
      ) {
        void loadThread(activeThreadId.value)
      }
    }
  } finally {
    stopProgress()
    if (ticket === generateRequest) generating.value = false
  }
}

function sourceFor(turn: ChatTurn, sourceId: string): QuestionSource | undefined {
  return turn.sources.find((source) => source.id === sourceId)
}

function citationLabel(turn: ChatTurn, sourceId: string): string {
  const source = sourceFor(turn, sourceId)
  if (!source) return '引用不可用'
  return `[库内 ${sourceId}] ${source.title || '未命名条目'} · ${recordedDay(source)}`
}

function citationTitle(turn: ChatTurn, sourceId: string): string {
  return sourceFor(turn, sourceId)?.excerpt || '引用不可用'
}

function openSource(turn: ChatTurn, sourceId: string): void {
  const source = sourceFor(turn, sourceId)
  if (source) emit('open-source', { entry_id: source.entry_id, version: source.version })
}

function codePoints(value: string): string[] {
  return Array.from(value)
}

function truncate(value: string, limit: number): string {
  return Array.from(value.normalize('NFC')).slice(0, limit).join('')
}

function answerBody(turn: ChatTurn): string {
  if (turn.blocked) return ''
  const paragraphs = turn.paragraphs
    .map((paragraph) => paragraph.text.trim())
    .filter((text) => text.length > 0)
  return (paragraphs.length ? paragraphs.join('\n\n') : turn.answer).trim()
}

function memoryTitle(turn: ChatTurn): string {
  const text = truncate(turn.question.trim().replace(/\s+/g, ' '), TITLE_LIMIT - 5)
  return `对话记忆：${text || '问答片段'}`
}

function turnKey(index: number): string {
  return String(index)
}

async function saveTurnNote(turn: ChatTurn, index: number): Promise<void> {
  const key = turnKey(index)
  if (saveBusyKey.value || savedNotes.value[key]) return
  const body = answerBody(turn)
  if (!body) {
    saveErrors.value = { ...saveErrors.value, [key]: '这条回答没有可保存的内容。' }
    return
  }
  const threadId = currentThread.value?.id
  if (!threadId) {
    saveErrors.value = { ...saveErrors.value, [key]: '当前对话不可用，请刷新后重试。' }
    return
  }
  const ticket = ++noteRequest
  saveBusyKey.value = key
  const nextErrors = { ...saveErrors.value }
  delete nextErrors[key]
  saveErrors.value = nextErrors
  try {
    const entry = await chatSaveNote(threadId, index)
    emit('saved')
    if (ticket !== noteRequest) return
    const savedBody = entry.body
    savedNotes.value = {
      ...savedNotes.value,
      [key]: { id: entry.id, version: entry.version, title: entry.title, body: savedBody },
    }
    const length = codePoints(savedBody).length
    queueStart.value = { ...queueStart.value, [key]: '1' }
    queueEnd.value = { ...queueEnd.value, [key]: String(Math.min(length, MEMORY_FRAGMENT_LIMIT)) }
  } catch (error) {
    if (ticket === noteRequest) {
      saveErrors.value = {
        ...saveErrors.value,
        [key]: describeChatError(error, 'note'),
      }
    }
  } finally {
    if (ticket === noteRequest) saveBusyKey.value = null
  }
}

interface QueueRange {
  start: number
  end: number
  body: string
  error: string
}

function parseQueueRange(index: number, note: SavedNote): QueueRange {
  const key = turnKey(index)
  const chars = codePoints(note.body)
  const startText = String(queueStart.value[key] ?? '').trim()
  const endText = String(queueEnd.value[key] ?? '').trim()
  if (!/^\d+$/.test(startText) || !/^\d+$/.test(endText)) {
    return { start: 0, end: 0, body: '', error: '请输入从 1 开始的整数起止位置。' }
  }
  const start = Number(startText)
  const end = Number(endText)
  if (
    !Number.isSafeInteger(start) ||
    !Number.isSafeInteger(end) ||
    start < 1 ||
    end < start ||
    end > chars.length
  ) {
    return { start: 0, end: 0, body: '', error: '片段范围超出已保存的回答内容。' }
  }
  if (end - start + 1 > MEMORY_FRAGMENT_LIMIT) {
    return { start: 0, end: 0, body: '', error: '片段最多 2,000 个字符。' }
  }
  const body = chars.slice(start - 1, end).join('').trim()
  if (!body) {
    return { start: 0, end: 0, body: '', error: '所选片段为空。' }
  }
  if (codePoints(body).length > MEMORY_FRAGMENT_LIMIT) {
    return { start: 0, end: 0, body: '', error: '片段最多 2,000 个字符。' }
  }
  return { start: start - 1, end, body, error: '' }
}

function queueRangeError(index: number): string {
  const note = savedNotes.value[turnKey(index)]
  if (!note) return ''
  return parseQueueRange(index, note).error
}

function queueExcerpt(index: number): string {
  const note = savedNotes.value[turnKey(index)]
  if (!note) return ''
  return parseQueueRange(index, note).body
}

async function queueTurnMemory(turn: ChatTurn, index: number): Promise<void> {
  const key = turnKey(index)
  const note = savedNotes.value[key]
  if (!note || queueBusyKey.value) return
  const range = parseQueueRange(index, note)
  if (range.error) {
    queueErrors.value = { ...queueErrors.value, [key]: range.error }
    return
  }
  const ticket = ++queueRequest
  queueBusyKey.value = key
  const nextErrors = { ...queueErrors.value }
  delete nextErrors[key]
  queueErrors.value = nextErrors
  const nextNotices = { ...queueNotices.value }
  delete nextNotices[key]
  queueNotices.value = nextNotices
  const source: MemorySource = {
    entry_id: note.id,
    version: note.version,
    start: range.start,
    end: range.end,
    title: note.title,
    excerpt: range.body,
    current_version: note.version,
    status: 'current',
  }
  try {
    await queueMemory(source, memoryTitle(turn), range.body)
    if (ticket !== queueRequest) return
    queueNotices.value = {
      ...queueNotices.value,
      [key]: '已加入待审核记忆，请到记忆审核中确认。',
    }
  } catch (error) {
    if (ticket === queueRequest) {
      queueErrors.value = {
        ...queueErrors.value,
        [key]: describeChatError(error, 'queue'),
      }
    }
  } finally {
    if (ticket === queueRequest) queueBusyKey.value = null
  }
}

function closeDialog(): void {
  if (generating.value) return
  const element = dialog.value
  if (props.presentation === 'dock' && element?.open) {
    if (element.classList.contains('is-closing')) return
    element.classList.add('is-closing')
    window.setTimeout(() => element.close(), 160)
    return
  }
  element?.close()
}

function handleCancel(event: Event): void {
  if (generating.value) {
    event.preventDefault()
    return
  }
  if (props.presentation === 'dock') {
    event.preventDefault()
    closeDialog()
  }
}

function usePrompt(prompt: string): void {
  question.value = prompt
  void nextTick(() => {
    questionInput.value?.focus()
    const end = question.value.length
    questionInput.value?.setSelectionRange(end, end)
  })
}

watch(() => props.initialQuestion, (value) => {
  if (!value || value === question.value) return
  usePrompt(value)
})

watch([question, keywords, webIds], () => {
  questionError.value = ''
  if (generating.value) return
  if (
    !preview.value &&
    !previewError.value &&
    !generateError.value &&
    !previewLoading.value
  ) {
    return
  }
  previewRequest += 1
  previewLoading.value = false
  discardPreview()
  previewError.value = ''
  generateError.value = ''
  progressText.value = ''
})

onMounted(() => {
  if (props.presentation === 'dock') dialog.value?.show()
  else showPage(dialog.value)
  void nextTick(() => questionInput.value?.focus())
  void loadThreads()
  void getModelSettings()
    .then((settings) => { modelSettings.value = settings })
    .catch(() => undefined)
  ticker = setInterval(() => {
    if (previewCreatedAt.value !== null) now.value = Date.now()
  }, 1_000)
})

onBeforeUnmount(() => {
  threadsRequest += 1
  threadRequest += 1
  previewRequest += 1
  generateRequest += 1
  deleteRequest += 1
  noteRequest += 1
  queueRequest += 1
  stopProgress()
  const previewId = preview.value?.preview_id
  if (previewId) void chatCancel(previewId).catch(() => undefined)
  if (ticker !== undefined) {
    clearInterval(ticker)
    ticker = undefined
  }
})
</script>

<template>
  <Teleport to="body">
    <dialog
      ref="dialog"
      class="confirmation-dialog conversations-dialog"
      :class="{ 'conversations-dialog--dock': presentation === 'dock' }"
      aria-labelledby="conversations-title"
      @close="emit('close')"
      @cancel="handleCancel"
    >
      <header class="dialog__header">
        <h2 id="conversations-title">{{ presentation === 'dock' ? '问问知迹' : 'AI 助手' }}</h2>
        <button class="button switch-assistant" :disabled="busy" @click="emit('questions')">
          <NavIcon name="search" />
          资料库问答
        </button>
        <button type="button" class="assistant-close" :disabled="generating" aria-label="关闭" title="关闭" @click="closeDialog">
          <NavIcon name="x" />
        </button>
      </header>

      <div v-if="presentation === 'dock'" class="assistant-dock-scope" aria-label="提问范围">
        <span>正在问：</span>
        <button type="button" :aria-pressed="scope === 'current'" :disabled="busy || Boolean(preview) || !currentContentTitle" @click="changeScope('current')">
          当前内容
        </button>
        <button type="button" :aria-pressed="scope === 'journal'" :disabled="busy || Boolean(preview)" @click="changeScope('journal')">
          全部日记
        </button>
        <button type="button" :aria-pressed="scope === 'knowledge'" :disabled="busy || Boolean(preview)" @click="changeScope('knowledge')">
          知识库
        </button>
        <button type="button" :aria-pressed="scope === 'plain'" :disabled="busy || Boolean(preview)" @click="changeScope('plain')">
          仅对话
        </button>
        <strong v-if="scope === 'current' && currentContentTitle">{{ currentContentTitle }}</strong>
      </div>

      <div class="conversations-body">
        <aside class="conversations-history" aria-label="对话历史">
          <div class="conversations-modes" role="group" aria-label="对话模式">
            <button
              type="button"
              :aria-pressed="mode === 'plain'"
              :disabled="busy"
              @click="changeMode('plain')"
            >
              普通对话
            </button>
            <button
              type="button"
              :aria-pressed="mode === 'library'"
              :disabled="busy"
              @click="changeMode('library')"
            >
              资料库对话
            </button>
          </div>
          <p class="conversations-hint">
            {{ mode === 'plain'
              ? '普通对话只使用本会话内容，不读取资料库。'
              : '资料库对话只使用你勾选的普通来源，不使用私人或高度私密原文。' }}
          </p>
          <p class="conversations-hint conversations-privacy-hint">
            对话历史仅保存在本机资料库；云端发送审计记录单独保留。
          </p>
          <div class="conversations-compact-history">
            <label>
              <span>当前对话</span>
              <select :value="activeThreadId ?? ''" :disabled="busy" @change="selectThread">
                <option value="">新对话</option>
                <option v-for="thread in modeThreads" :key="thread.id" :value="thread.id">
                  {{ thread.title || '未命名对话' }} · {{ thread.count }} 轮
                </option>
              </select>
            </label>
            <div>
              <button type="button" class="button" :disabled="busy" @click="newConversation">新建</button>
              <button v-if="activeThreadSummary" type="button" class="button" :disabled="busy"
                @click="askDelete(activeThreadSummary)">删除</button>
            </div>
          </div>
          <button type="button" class="button button--primary conversations-new" :disabled="busy" @click="newConversation">
            新建{{ mode === 'plain' ? '普通' : '资料库' }}对话
          </button>
          <p v-if="listNotice" class="conversations-notice" role="status">{{ listNotice }}</p>

          <p v-if="threadsLoading" class="conversations-status" role="status">正在读取对话历史…</p>
          <div v-else-if="threadsError" class="conversations-error" role="alert">
            <p>{{ threadsError }}</p>
            <button type="button" class="button" @click="loadThreads">重试</button>
          </div>
          <ul v-else-if="modeThreads.length" class="conversations-thread-list" aria-label="历史对话">
            <li
              v-for="thread in modeThreads"
              :key="thread.id"
              :class="{ 'conversations-thread--active': thread.id === activeThreadId }"
            >
              <button
                type="button"
                class="conversations-thread"
                :disabled="busy"
                @click="openThread(thread)"
              >
                <strong>{{ thread.title || '未命名对话' }}</strong>
                <span>{{ formatDateTime(thread.updated_at) }} · {{ thread.count }} 轮</span>
              </button>
              <button
                type="button"
                class="button conversations-thread-delete"
                :disabled="busy"
                :aria-label="`删除对话 ${thread.title || '未命名对话'}`"
                @click="askDelete(thread)"
              >
                删除
              </button>
            </li>
          </ul>
          <p v-else class="conversations-hint">
            还没有{{ mode === 'plain' ? '普通' : '资料库' }}对话。预览并确认发送，收到回答后会创建会话。
          </p>

          <div v-if="pendingDelete" class="conversations-delete" role="alertdialog" aria-labelledby="conversations-delete-title">
            <p id="conversations-delete-title" class="conversations-delete__title">
              删除「{{ pendingDelete?.title || '未命名对话' }}」？
            </p>
            <p>对话历史会从本机移除，但云端发送审计记录会保留。</p>
            <p v-if="deleteError" class="conversations-error-text" role="alert">{{ deleteError }}</p>
            <div class="conversations-delete__actions">
              <button type="button" class="button" :disabled="deleting" @click="dismissDelete">取消</button>
              <button type="button" class="button button--danger" :disabled="deleting" @click="confirmDelete">
                {{ deleting ? '正在删除…' : '确认删除' }}
              </button>
            </div>
          </div>
        </aside>

        <section class="conversations-main" aria-label="当前对话">
          <p v-if="threadLoading" class="conversations-status" role="status">正在读取对话…</p>
          <div v-else-if="threadError" class="conversations-error" role="alert">
            <p>{{ threadError }}</p>
            <div class="conversations-actions">
              <button type="button" class="button" :disabled="busy" @click="retryThread">重新读取</button>
              <button type="button" class="button" :disabled="busy" @click="newConversation">新建对话</button>
            </div>
          </div>

          <template v-else>
            <template v-if="preview">
              <section
                ref="confirmSection"
                class="conversations-confirm"
                tabindex="-1"
                aria-labelledby="conversations-confirm-title"
              >
                <header class="conversations-confirm__header">
                  <div>
                    <h3 id="conversations-confirm-title">确认发送</h3>
                    <p class="conversations-hint" :class="{ 'conversations-confirm__meta--off': !redact }">
                      {{ redact ? '已脱敏' : '未脱敏' }} ·
                      {{ mode === 'plain' ? '仅对话' : '资料库' }} ·
                      {{ preview.context.length ? `附带 ${preview.context.length} 轮历史` : '不附带历史' }}
                    </p>
                  </div>
                  <button type="button" class="button" :disabled="generating" @click="cancelPreview">
                    返回修改
                  </button>
                </header>

                <div class="conversations-confirm__body">
                  <dl class="conversations-facts conversations-facts--compact">
                    <div><dt>服务</dt><dd>{{ preview.provider || '未配置' }}</dd></div>
                    <div><dt>模型</dt><dd>{{ preview.model || '未提供' }}</dd></div>
                    <div><dt>收费预留上限</dt><dd>{{ formatUsd(preview.estimated_points) }}</dd></div>
                    <div><dt>可用预算</dt><dd>{{ preview.usage ? formatUsd(preview.usage.available) : '未读取' }}</dd></div>
                  </dl>
                  <p v-if="preview.endpoint" class="conversations-hint">发送地址：{{ preview.endpoint }}</p>

                  <details class="conversations-outgoing">
                    <summary>查看将发送的问题与历史</summary>
                    <div class="conversations-send-block">
                      <p class="conversations-label">将发送的问题</p>
                      <p class="conversations-question">{{ preview.question }}</p>
                    </div>
                    <div class="conversations-send-block">
                      <p class="conversations-label">将附带的历史</p>
                      <ul v-if="preview.context.length" class="conversations-context">
                        <li v-for="(item, index) in preview.context" :key="index">
                          <p><strong>问：</strong>{{ item.question }}</p>
                          <p><strong>答：</strong>{{ item.answer }}</p>
                        </li>
                      </ul>
                      <p v-else class="conversations-hint">本次不附带历史。</p>
                    </div>
                  </details>

                  <div v-if="mode === 'library'" class="conversations-send-block">
                    <p class="conversations-label">候选普通来源（默认全部选中）</p>
                    <ul v-if="previewSources.length" class="conversations-source-list">
                      <li v-for="source in previewSources" :key="source.id">
                        <label class="conversations-source">
                          <input
                            v-model="selectedIds"
                            type="checkbox"
                            :value="source.id"
                            :disabled="busy"
                          />
                          <span class="conversations-source__body">
                            <span class="conversations-source__title">
                              {{ source.title || '未命名条目' }}
                              <span class="conversations-source__meta">v{{ source.version }} · 记录于 {{ recordedDay(source) }}</span>
                            </span>
                            <span class="conversations-source__excerpt">{{ source.excerpt || '（空片段）' }}</span>
                            <span class="conversations-source__range">第 {{ source.start + 1 }}–{{ source.end }} 个字符</span>
                          </span>
                        </label>
                      </li>
                    </ul>
                    <p v-else class="conversations-warning">没有找到可供引用的普通来源。</p>
                  </div>
                  <p v-else class="conversations-hint">
                    普通对话不读取资料库，也不会发送任何原文片段。
                  </p>

                  <p v-if="sendBlocker" class="conversations-warning" role="alert">{{ sendBlocker }}</p>
                </div>

                <footer class="conversations-confirm__footer">
                  <p class="conversations-hint">
                    确认后才会把上面的问题、所选历史和勾选来源发送给所示服务商。
                  </p>
                  <button
                    type="button"
                    class="button button--primary"
                    :disabled="!canSend"
                    :aria-busy="generating"
                    @click="sendTurn"
                  >
                    {{ generating ? '正在生成…' : '确认并发送' }}
                  </button>
                </footer>
              </section>

              <div v-if="generating" class="conversations-progress" role="status">
                <p>{{ progressText || '正在生成…' }}</p>
                <p v-if="mode === 'plain' && stream" class="conversations-hint">
                  正在每 200 毫秒读取本机生成进度。
                </p>
              </div>
            </template>

            <template v-else>
            <header v-if="currentThread" class="conversations-current">
              <h3>{{ activeThreadSummary?.title || '当前对话' }}</h3>
              <p class="conversations-hint">
                {{ currentThread?.mode === 'plain' ? '普通对话' : '资料库对话' }} · {{ turns.length }} 轮 · 历史仅保存在本机
              </p>
            </header>

            <p v-if="blocked" class="conversations-blocked" role="alert">
              这段对话引用的原文已改版、删除、遗忘或隐私收紧，历史回答和引用不再展示，且不能继续。请新建对话。
            </p>

            <div class="conversations-turns" aria-live="polite">
              <article v-for="(turn, index) in turns" :key="turnKey(index)" class="conversations-turn">
                <p class="conversations-label">问题</p>
                <p class="conversations-question">{{ turn.question }}</p>
                <p class="conversations-meta">
                  {{ formatDateTime(turn.created_at) }} · {{ turn.model || '模型未记录' }}
                </p>

                <template v-if="!blocked">
                  <template v-if="turn.paragraphs.length">
                    <div v-for="(paragraph, paragraphIndex) in turn.paragraphs" :key="paragraphIndex" class="conversations-paragraph">
                      <p>{{ paragraph.text }}</p>
                      <div v-if="paragraph.source_ids.length" class="conversations-citations" aria-label="引用来源">
                        <button
                          v-for="sourceId in paragraph.source_ids"
                          :key="sourceId"
                          type="button"
                          class="button conversations-citation"
                          :disabled="!sourceFor(turn, sourceId)"
                          :title="citationTitle(turn, sourceId)"
                          @click="openSource(turn, sourceId)"
                        >
                          {{ citationLabel(turn, sourceId) }}
                        </button>
                      </div>
                    </div>
                  </template>
                  <p v-else-if="mode === 'library' && turn.sources.length && !turn.answer" class="conversations-warning">
                    依据不足：现有普通来源无法支持可靠回答。
                  </p>
                  <p v-else class="conversations-answer">
                    {{ turn.answer || '（未返回回答内容）' }}
                  </p>
                  <p v-if="turn.paragraphs.length && turn.sources.length" class="conversations-hint">
                    引用只展示普通资料；点击可打开对应条目。原文改版时会提示当前显示最新版本。
                  </p>

                  <div class="conversations-turn-actions">
                    <button
                      type="button"
                      class="button"
                      :disabled="Boolean(saveBusyKey) || Boolean(savedNotes[turnKey(index)]) || !answerBody(turn)"
                      @click="saveTurnNote(turn, index)"
                    >
                      {{ savedNotes[turnKey(index)]
                        ? '已保存为私人笔记'
                        : saveBusyKey === turnKey(index)
                          ? '正在保存…'
                          : '保存为私人笔记' }}
                    </button>
                    <p v-if="saveErrors[turnKey(index)]" class="conversations-error-text" role="alert">
                      {{ saveErrors[turnKey(index)] }}
                    </p>
                    <p v-if="mode === 'library'" class="conversations-hint">
                      保存后，笔记会关联本轮及此前各轮选用的资料。来源改为高度私密时，笔记也会同步收紧。
                    </p>
                  </div>

                  <div v-if="savedNotes[turnKey(index)]" class="conversations-memory">
                    <p class="conversations-label">从这条已保存私人笔记加入待审核记忆（可选）</p>
                    <p class="conversations-hint">
                      按 Unicode 字符计数，起止均包含，最多 2,000 个字符。需再次明确确认后才会加入。
                    </p>
                    <div class="conversations-range">
                      <label>
                        起始字符
                        <input
                          v-model="queueStart[turnKey(index)]"
                          type="number"
                          min="1"
                          :disabled="Boolean(queueBusyKey)"
                        />
                      </label>
                      <label>
                        结束字符
                        <input
                          v-model="queueEnd[turnKey(index)]"
                          type="number"
                          min="1"
                          :disabled="Boolean(queueBusyKey)"
                        />
                      </label>
                    </div>
                    <pre v-if="queueExcerpt(index)" class="conversations-excerpt">{{ queueExcerpt(index) }}</pre>
                    <p v-if="queueRangeError(index)" class="conversations-error-text" role="alert">
                      {{ queueRangeError(index) }}
                    </p>
                    <button
                      type="button"
                      class="button"
                      :disabled="Boolean(queueBusyKey) || Boolean(queueRangeError(index))"
                      @click="queueTurnMemory(turn, index)"
                    >
                      {{ queueBusyKey === turnKey(index) ? '正在加入…' : '加入待审核记忆' }}
                    </button>
                    <p v-if="queueNotices[turnKey(index)]" class="conversations-notice" role="status">
                      {{ queueNotices[turnKey(index)] }}
                    </p>
                    <p v-if="queueErrors[turnKey(index)]" class="conversations-error-text" role="alert">
                      {{ queueErrors[turnKey(index)] }}
                    </p>
                  </div>
                </template>
              </article>

              <div v-if="!turns.length" class="conversations-empty-state">
                <span class="conversations-empty-state__mark" aria-hidden="true"><NavIcon name="assistant" /></span>
                <template v-if="activeThreadId">
                  <h3>这段对话暂时没有可显示的轮次</h3>
                  <p>可以重新读取，或开始一段新对话。</p>
                </template>
                <template v-else>
                  <h3>从你的记录里找回线索</h3>
                  <p>选择提问范围，然后直接输入问题。回答会标明实际使用的来源。</p>
                  <div class="conversations-suggestions" aria-label="问题示例">
                    <button v-for="prompt in promptSuggestions" :key="prompt" type="button" :disabled="busy" @click="usePrompt(prompt)">
                      {{ prompt }}
                    </button>
                  </div>
                </template>
              </div>
            </div>

            <section class="conversations-compose" aria-labelledby="conversations-compose-title">
              <h3 id="conversations-compose-title" class="visually-hidden">{{ activeThreadId ? '继续对话' : '开始提问' }}</h3>

              <div v-if="blocked" class="conversations-blocked" role="alert">
                <p>这段对话引用的原文已改版、删除、遗忘或隐私收紧，不能继续。请新建对话。</p>
                <button type="button" class="button" :disabled="busy" @click="newConversation">新建对话</button>
              </div>

              <template v-else>
                <form class="conversations-ask" @submit.prevent="requestPreview">
                  <label class="conversations-field" for="conversations-question">
                    <span>问题</span>
                    <textarea
                      id="conversations-question"
                      ref="questionInput"
                      v-model="question"
                      rows="2"
                      maxlength="500"
                      autocomplete="off"
                      :placeholder="mode === 'plain'
                        ? '例如：帮我把这个想法整理成三步。'
                        : '例如：我关于旅行的想法有哪些变化？'"
                      :disabled="busy"
                      :aria-invalid="questionError ? 'true' : undefined"
                      :aria-describedby="questionError ? 'conversations-question-error' : 'conversations-question-hint'"
                    ></textarea>
                  </label>
                  <p id="conversations-question-hint" class="conversations-hint" :class="{ 'visually-hidden': !showQuestionGuide }">
                    {{ questionLength }}/{{ QUESTION_LIMIT }} · 发送前会确认来源、模型与费用。
                  </p>
                  <p v-if="questionError" id="conversations-question-error" class="conversations-error-text" role="alert">
                    {{ questionError }}
                  </p>

                  <div class="conversations-actions">
                    <button type="submit" class="button button--primary" :disabled="busy">
                      {{ previewLoading ? '正在准备确认…' : '发送' }}
                    </button>
                    <button type="button" class="button" :disabled="busy" @click="openSources">
                      <NavIcon name="search" />
                      添加来源
                      <span v-if="webIds.length" class="conversations-source-count">联网 {{ webIds.length }}</span>
                    </button>
                  </div>
                </form>

                <div v-if="previewError" class="conversations-error" role="alert">
                  <p>{{ previewError }}</p>
                  <button type="button" class="button" :disabled="busy" @click="requestPreview">重试预览</button>
                </div>

                <div v-if="generateError" class="conversations-error" role="alert">
                  <p>{{ generateError }}</p>
                  <button type="button" class="button" :disabled="busy" @click="requestPreview">重新生成预览</button>
                  <button
                    v-if="fallbackProfile"
                    type="button"
                    class="button"
                    :disabled="busy"
                    @click="useFallbackModel"
                  >
                    改用备用模型 · {{ fallbackProfile.name }}
                  </button>
                </div>
              </template>
            </section>
            </template>
          </template>
        </section>
      </div>
    </dialog>

    <dialog
      ref="sourceDialog"
      class="confirmation-dialog conversations-sources-dialog"
      aria-labelledby="conversations-sources-title"
    >
      <header class="dialog__header">
        <h2 id="conversations-sources-title">添加来源</h2>
        <button type="button" class="button" @click="closeSources">完成</button>
      </header>
      <div class="dialog__body conversations-sources-body">
        <OnlineSources :key="webSession" v-model="webIds" :disabled="busy" open />
        <label v-if="mode === 'library'" class="conversations-field" for="conversations-keywords">
          <span>检索关键词（可选）</span>
          <input
            id="conversations-keywords"
            v-model="keywords"
            type="text"
            maxlength="128"
            autocomplete="off"
            placeholder="用空格分隔，仅用于本机检索普通来源"
            :disabled="busy"
          />
        </label>
        <p v-if="mode === 'library' && keywordLength" class="conversations-hint">
          {{ keywordLength }}/{{ KEYWORD_LIMIT }} · 仅影响本机候选来源
        </p>
        <p class="conversations-hint">
          {{ mode === 'library'
            ? '关键词只用于在本机查找候选来源；联网摘录会进入下一次发送预览。'
            : '普通对话不读取资料库，只可添加联网参考；联网摘录会进入下一次发送预览。' }}
        </p>
      </div>
    </dialog>
  </Teleport>
</template>

<style scoped>
.confirmation-dialog.conversations-dialog {
  width: min(1040px, calc(100vw - 2rem));
  max-height: calc(100dvh - 2rem);
}
.confirmation-dialog.conversations-dialog[open] {
  display: flex;
  flex-direction: column;
}
.confirmation-dialog.conversations-dialog--dock {
  position: fixed;
  z-index: 30;
  inset: var(--topbar) 0 0 auto;
  width: min(430px, calc(100vw - 56px));
  height: auto;
  max-height: none;
  margin: 0;
  border-width: 0 0 0 1px;
  border-radius: 0;
  box-shadow: -18px 0 56px rgb(30 40 39 / 20%);
}
.conversations-dialog--dock[open] {
  animation: assistant-dock-in 230ms cubic-bezier(.2, .8, .2, 1) both;
}
.conversations-dialog--dock.is-closing {
  animation: assistant-dock-out 160ms ease-in both;
  pointer-events: none;
}
@keyframes assistant-dock-in {
  from { opacity: 0; transform: translate3d(22px, 0, 0); }
  to { opacity: 1; transform: translate3d(0, 0, 0); }
}
@keyframes assistant-dock-out {
  from { opacity: 1; transform: translate3d(0, 0, 0); }
  to { opacity: 0; transform: translate3d(18px, 0, 0); }
}
.conversations-dialog--dock .dialog__header {
  min-height: 58px;
  padding-inline: 16px 12px;
  background: var(--paper, var(--surface));
}
.dialog__header .assistant-close {
  display: grid;
  width: 34px;
  min-height: 34px;
  flex: none;
  padding: 0;
  place-items: center;
  border: 0;
  border-radius: 8px;
  background: transparent;
  color: var(--muted);
}
.dialog__header .assistant-close:hover:not(:disabled) {
  background: var(--active);
  color: var(--text);
}
.conversations-dialog--dock .switch-assistant {
  border: 0;
  background: transparent;
  color: var(--muted);
  font-size: 11px;
}
.assistant-dock-scope {
  display: flex;
  flex: none;
  flex-wrap: wrap;
  align-items: center;
  gap: 5px;
  padding: 9px 16px;
  border-bottom: 1px solid var(--line);
  background: var(--panel, var(--sidebar));
  color: var(--muted);
  font-size: 11px;
}
.assistant-dock-scope > span { margin-right: 2px; }
.assistant-dock-scope button {
  min-height: 27px;
  padding: 3px 8px;
  border: 1px solid var(--line);
  border-radius: 999px;
  background: var(--paper, var(--surface));
  color: var(--muted);
  font-size: 11px;
}
.assistant-dock-scope button[aria-pressed="true"] {
  border-color: color-mix(in srgb, var(--accent) 28%, var(--line));
  background: var(--active);
  color: var(--accent);
  font-weight: 650;
}
.assistant-dock-scope strong {
  width: 100%;
  overflow: hidden;
  color: var(--text);
  font-size: 11px;
  font-weight: 500;
  text-overflow: ellipsis;
  white-space: nowrap;
}
.conversations-dialog--dock .conversations-body {
  min-height: 0;
  flex: 1;
  grid-template-columns: 1fr;
  overflow: hidden;
  padding: 0;
}
.conversations-dialog--dock .conversations-history {
  display: none;
}
.conversations-dialog--dock .conversations-main {
  display: flex;
  min-height: 0;
  flex-direction: column;
  overflow: hidden;
  padding: 14px 16px 18px;
}
.conversations-dialog--dock .switch-assistant {
  margin-left: auto;
}
.conversations-dialog .dialog__header { flex: none; }
.conversations-body {
  display: grid;
  grid-template-columns: minmax(12rem, 16rem) minmax(0, 1fr);
  flex: 1;
  min-height: 0;
  overflow: hidden;
}
.conversations-history {
  min-height: 0;
  overflow: auto;
  padding: 12px;
  border-right: 1px solid var(--line);
  background: var(--sidebar);
}
.conversations-main {
  min-height: 0;
  overflow: auto;
  padding: 12px 16px 16px;
  scrollbar-gutter: stable;
}
.conversations-modes {
  display: flex;
  flex-wrap: wrap;
  gap: 4px;
}
.conversations-modes button {
  flex: 1 1 6rem;
  padding: 5px 8px;
  border: 1px solid var(--line);
  border-radius: 4px;
  background: var(--surface);
  color: var(--text);
  cursor: pointer;
}
.conversations-modes button[aria-pressed="true"] {
  border-color: var(--accent);
  background: var(--active);
  color: var(--accent);
  font-weight: 600;
}
.conversations-compact-history { display: none; }
.conversations-new { width: 100%; margin-top: 8px; }
.conversations-thread-list {
  display: grid;
  gap: 4px;
  margin: 10px 0 0;
  padding: 0;
  list-style: none;
}
.conversations-thread-list li {
  display: flex;
  gap: 4px;
  align-items: stretch;
}
.conversations-thread-list li + li { border-top: 1px solid var(--line); padding-top: 4px; }
.conversations-thread {
  display: grid;
  flex: 1;
  min-width: 0;
  gap: 2px;
  padding: 7px 8px;
  border: 1px solid transparent;
  border-radius: 4px;
  background: transparent;
  color: var(--text);
  text-align: left;
  cursor: pointer;
}
.conversations-thread:hover:not(:disabled) { background: var(--surface); }
.conversations-thread strong,
.conversations-thread span {
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}
.conversations-thread span { color: var(--muted); font-size: 12px; }
.conversations-thread--active .conversations-thread {
  border-color: color-mix(in srgb, var(--accent) 24%, var(--line));
  background: var(--active);
  color: var(--accent);
  box-shadow: inset 3px 0 var(--accent);
}
.conversations-thread-delete { flex: none; align-self: center; }
.conversations-delete {
  margin-top: 10px;
  padding: 9px;
  border: 1px solid var(--error-line);
  border-radius: 4px;
  background: var(--error-bg);
}
.conversations-delete p { margin: 0 0 6px; overflow-wrap: anywhere; }
.conversations-delete__title { font-weight: 650; }
.conversations-delete__actions { display: flex; flex-wrap: wrap; gap: 6px; }
.conversations-main h3 {
  margin: 0 0 8px;
  font-size: 14px;
  font-weight: 650;
}
.conversations-current { margin-bottom: 10px; }
.conversations-current h3 { margin-bottom: 2px; }
.conversations-turns {
  display: grid;
  gap: 10px;
}
.conversations-dialog--dock .conversations-turns {
  min-height: 0;
  flex: 1;
  align-content: start;
  overflow: auto;
  padding-right: 4px;
  scrollbar-gutter: stable;
}
.conversations-turn {
  padding: 12px;
  border: 1px solid var(--line);
  border-radius: 12px;
  background: linear-gradient(145deg, var(--surface), var(--sidebar));
  box-shadow: 0 3px 12px color-mix(in srgb, var(--accent) 6%, transparent);
}
.conversations-label {
  margin: 0 0 3px;
  color: var(--muted);
  font-size: 12px;
}
.conversations-question {
  margin: 0;
  padding: 9px 11px;
  border: 1px solid var(--line);
  border-radius: 10px;
  background: var(--surface);
  font-size: 13px;
  line-height: 1.6;
  white-space: pre-wrap;
  overflow-wrap: anywhere;
}
.conversations-meta {
  margin: 5px 0 0;
  color: var(--muted);
  font-size: 12px;
  overflow-wrap: anywhere;
}
.conversations-answer,
.conversations-paragraph p {
  margin: 8px 0 0;
  padding: 10px 12px;
  border: 1px solid color-mix(in srgb, var(--accent) 12%, var(--line));
  border-radius: 10px;
  background: var(--surface);
  font-size: 13px;
  line-height: 1.65;
  white-space: pre-wrap;
  overflow-wrap: anywhere;
}
.conversations-paragraph + .conversations-paragraph { margin-top: 8px; }
.conversations-citations {
  display: flex;
  flex-wrap: wrap;
  gap: 6px;
  margin-top: 6px;
}
.conversations-citation {
  max-width: 100%;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
  color: var(--accent);
}
.conversations-turn-actions {
  display: flex;
  flex-wrap: wrap;
  gap: 8px;
  align-items: center;
  margin-top: 8px;
}
.conversations-memory {
  margin-top: 9px;
  padding-top: 9px;
  border-top: 1px dashed var(--line);
}
.conversations-range {
  display: flex;
  flex-wrap: wrap;
  gap: 8px;
  margin-top: 6px;
}
.conversations-range label {
  display: grid;
  gap: 3px;
  color: var(--muted);
  font-size: 12px;
}
.conversations-range input {
  width: 7rem;
  min-height: 30px;
  padding: 3px 7px;
  border: 1px solid var(--border);
  border-radius: 4px;
  background: var(--surface);
}
.conversations-excerpt {
  max-height: 8rem;
  margin: 7px 0;
  padding: 7px 9px;
  overflow: auto;
  border: 1px solid var(--line);
  border-radius: 4px;
  background: var(--sidebar);
  font-size: 12px;
  line-height: 1.55;
  white-space: pre-wrap;
  overflow-wrap: anywhere;
}
.conversations-empty {
  margin: 8px 0;
  color: var(--muted);
  font-size: 13px;
}
.conversations-empty-state {
  display: grid;
  justify-items: start;
  gap: 9px;
  padding: 22px 4px;
}
.conversations-empty-state__mark {
  display: grid;
  width: 38px;
  height: 38px;
  place-items: center;
  border-radius: 11px;
  background: var(--active);
  color: var(--accent);
}
.conversations-empty-state h3 {
  margin: 2px 0 0;
  font: 650 16px/1.4 var(--serif);
}
.conversations-empty-state p {
  max-width: 34em;
  margin: 0;
  color: var(--muted);
  font-size: 12px;
  line-height: 1.65;
}
.conversations-suggestions {
  display: grid;
  width: 100%;
  gap: 6px;
  margin-top: 4px;
}
.conversations-suggestions button {
  width: 100%;
  padding: 8px 10px;
  border: 1px solid var(--line);
  border-radius: 9px;
  background: color-mix(in srgb, var(--paper) 72%, transparent);
  color: var(--muted);
  font-size: 11px;
  line-height: 1.5;
  text-align: left;
}
.conversations-suggestions button:hover:not(:disabled) {
  border-color: color-mix(in srgb, var(--accent) 28%, var(--line));
  background: var(--active);
  color: var(--text);
}
.conversations-compose {
  margin-top: 14px;
  padding: 14px;
  border: 1px solid var(--line);
  border-radius: 14px;
  background: var(--sidebar);
}
.conversations-dialog--dock .conversations-compose {
  flex: none;
  margin-top: 10px;
  padding: 12px 0 0;
  border: 0;
  border-top: 1px solid var(--line);
  border-radius: 0;
  background: transparent;
}
.conversations-ask { margin: 0; }
.conversations-field {
  display: grid;
  gap: 4px;
  margin-top: 6px;
}
.conversations-field span { color: var(--muted); font-size: 13px; }
.conversations-field textarea,
.conversations-field input {
  width: 100%;
  min-width: 0;
  padding: 8px 10px;
  border: 1px solid var(--border);
  border-radius: 9px;
  background: var(--surface);
  color: var(--text);
  font: inherit;
  font-size: 13px;
  line-height: 1.5;
  resize: vertical;
}
.conversations-field textarea { min-height: 4.2rem; max-height: 12rem; }
.conversations-field textarea[aria-invalid="true"] { border-color: var(--error); }
.conversations-actions {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 8px;
  margin-top: 8px;
}
.conversations-actions .button {
  display: inline-flex;
  align-items: center;
  gap: 5px;
}
.conversations-actions .button--primary { min-width: 132px; justify-content: center; }
.conversations-source-count {
  padding: 0 5px;
  border-radius: 999px;
  background: var(--active);
  color: var(--accent);
  font-size: 11px;
  font-weight: 600;
  white-space: nowrap;
}
.conversations-facts {
  display: grid;
  grid-template-columns: repeat(auto-fit, minmax(7.2rem, 1fr));
  gap: 6px;
  margin: 8px 0 10px;
}
.conversations-facts > div {
  min-width: 0;
  padding: 6px 8px;
  border: 1px solid var(--line);
  border-radius: 9px;
  background: var(--sidebar);
}
.conversations-facts dt { color: var(--muted); font-size: 12px; }
.conversations-facts dd {
  margin: 2px 0 0;
  font-variant-numeric: tabular-nums;
  overflow-wrap: anywhere;
}
.conversations-facts--compact {
  grid-template-columns: repeat(2, minmax(0, 1fr));
  margin: 0;
}
.conversations-facts--compact > div { padding: 5px 7px; }
.conversations-send-block { margin-top: 9px; }
.conversations-context {
  display: grid;
  gap: 5px;
  margin: 0;
  padding: 0;
  list-style: none;
}
.conversations-context li {
  padding: 7px 9px;
  border: 1px solid var(--line);
  border-radius: 9px;
  background: var(--chrome);
  font-size: 12px;
  line-height: 1.55;
}
.conversations-context p {
  margin: 0;
  white-space: pre-wrap;
  overflow-wrap: anywhere;
}
.conversations-context p + p { margin-top: 4px; }
.conversations-source-list {
  margin: 0;
  padding: 0;
  list-style: none;
  border: 1px solid var(--line);
  border-radius: 10px;
  background: var(--surface);
}
.conversations-source-list li + li { border-top: 1px solid var(--line); }
.conversations-source-list li {
  animation: source-in 190ms cubic-bezier(.2, .8, .2, 1) both;
}
.conversations-source-list li:nth-child(2) { animation-delay: 35ms; }
.conversations-source-list li:nth-child(3) { animation-delay: 70ms; }
.conversations-source-list li:nth-child(4) { animation-delay: 105ms; }
.conversations-citation {
  transition: color 150ms ease, background-color 170ms ease, border-color 170ms ease, transform 150ms ease;
}
.conversations-citation:hover { transform: translate3d(0, -1px, 0); }
.conversations-citation:active { transform: translate3d(0, 1px, 0); }
@keyframes source-in {
  from { opacity: 0; transform: translate3d(0, 5px, 0); }
  to { opacity: 1; transform: translate3d(0, 0, 0); }
}
.conversations-source {
  display: flex;
  gap: 8px;
  align-items: flex-start;
  padding: 8px 10px;
  cursor: pointer;
}
.conversations-source input { flex: none; margin-top: 3px; }
.conversations-source__body { display: grid; gap: 2px; min-width: 0; }
.conversations-source__title { font-size: 13px; font-weight: 600; overflow-wrap: anywhere; }
.conversations-source__meta { color: var(--muted); font-weight: 400; font-size: 12px; }
.conversations-source__excerpt {
  max-height: 7.5rem;
  padding: 5px 7px;
  overflow: auto;
  border: 1px solid var(--line);
  border-radius: 7px;
  background: var(--chrome);
  font-size: 12px;
  line-height: 1.55;
  white-space: pre-wrap;
  overflow-wrap: anywhere;
}
.conversations-source__range { color: var(--muted); font-size: 12px; }
.conversations-confirm {
  display: flex;
  flex: 1;
  min-height: 0;
  flex-direction: column;
  overflow: hidden;
  border: 1px solid var(--line);
  border-radius: 14px;
  background: var(--paper);
  outline: none;
}
.conversations-confirm:focus-visible {
  outline: 2px solid var(--accent);
  outline-offset: 2px;
}
.conversations-confirm__header {
  display: flex;
  flex: none;
  flex-wrap: wrap;
  align-items: flex-start;
  justify-content: space-between;
  gap: 8px 12px;
  padding: 12px 14px 10px;
  border-bottom: 1px solid var(--line);
}
.conversations-confirm__header h3 { margin: 0 0 2px; }
.conversations-confirm__header .conversations-hint { margin: 0; }
.conversations-confirm__meta--off { color: var(--warning); }
.conversations-confirm__body {
  display: grid;
  min-height: 0;
  align-content: start;
  gap: 8px;
  overflow: auto;
  padding: 12px 14px;
  scrollbar-gutter: stable;
}
.conversations-confirm__body .conversations-hint { margin: 0; }
.conversations-confirm__footer {
  position: sticky;
  z-index: 1;
  bottom: 0;
  display: flex;
  flex: none;
  flex-wrap: wrap;
  align-items: center;
  justify-content: flex-end;
  gap: 8px 12px;
  padding: 10px 14px;
  border-top: 1px solid var(--line);
  background: var(--paper);
}
.conversations-confirm__footer .conversations-hint { flex: 1 1 12rem; margin: 0; }
.conversations-outgoing {
  border: 1px solid var(--line);
  border-radius: 10px;
  background: var(--sidebar);
  font-size: 12px;
}
.conversations-outgoing > summary {
  display: flex;
  min-height: 34px;
  align-items: center;
  padding: 4px 10px;
  color: var(--muted);
  cursor: pointer;
  list-style: none;
}
.conversations-outgoing > summary::-webkit-details-marker { display: none; }
.conversations-outgoing > summary::after {
  margin-left: auto;
  content: "›";
  color: var(--faint);
  font-size: 18px;
  transform: rotate(90deg);
  transition: transform 160ms ease;
}
.conversations-outgoing[open] > summary::after { transform: rotate(-90deg); }
.conversations-outgoing > div { padding: 0 10px 10px; }

.conversations-sources-dialog {
  width: min(34rem, calc(100vw - 2rem));
  max-height: min(40rem, calc(100dvh - 2rem));
}
.confirmation-dialog.conversations-sources-dialog[open] {
  display: flex;
  flex-direction: column;
}
.conversations-sources-body {
  display: grid;
  flex: 1;
  min-height: 0;
  gap: 12px;
  overflow: auto;
  align-content: start;
}
.conversations-sources-body .conversations-field { margin-top: 0; }
.conversations-sources-body .conversations-hint { margin: 0; }

.conversations-progress {
  margin-top: 10px;
  padding: 8px 10px;
  border: 1px solid var(--line);
  border-radius: 9px;
  background: var(--sidebar);
}
.conversations-progress p { margin: 0; overflow-wrap: anywhere; }
.conversations-progress p + p { margin-top: 4px; }
.conversations-hint {
  margin: 5px 0 0;
  color: var(--muted);
  font-size: 12px;
  line-height: 1.5;
  overflow-wrap: anywhere;
}
.conversations-status { margin: 8px 0 0; color: var(--muted); font-size: 13px; }
.conversations-notice { margin: 6px 0 0; color: var(--accent); font-size: 12px; overflow-wrap: anywhere; }
.conversations-error {
  margin: 8px 0;
  padding: 8px 10px;
  border: 1px solid var(--error-line);
  border-radius: 9px;
  background: var(--error-bg);
}
.conversations-error p { margin: 0 0 7px; overflow-wrap: anywhere; }
.conversations-error p:last-child { margin-bottom: 0; }
.conversations-error-text { margin: 4px 0 0; color: var(--error); font-size: 13px; overflow-wrap: anywhere; }
.conversations-warning {
  margin: 8px 0 0;
  color: var(--warning);
  font-size: 13px;
  overflow-wrap: anywhere;
}
.conversations-blocked {
  padding: 8px 10px;
  border: 1px solid var(--error-line);
  border-radius: 9px;
  background: var(--error-bg);
}
.conversations-blocked p { margin: 0 0 8px; overflow-wrap: anywhere; }
.button--danger {
  border-color: var(--error);
  background: var(--error);
  color: var(--on-accent);
}
.button--danger:hover:not(:disabled) { filter: brightness(0.92); }
@media (max-width: 760px) {
  .confirmation-dialog.conversations-dialog {
    width: calc(100vw - 1rem);
    max-height: calc(100dvh - 1rem);
  }
  .conversations-body {
    display: block;
    overflow: visible;
  }
  .conversations-history {
    max-height: none;
    overflow: visible;
    border-right: 0;
    border-bottom: 1px solid var(--line);
  }
  .conversations-compact-history {
    display: grid;
    grid-template-columns: minmax(0, 1fr) auto;
    align-items: end;
    gap: 8px;
    margin-top: 10px;
  }
  .conversations-compact-history label { display: grid; gap: 4px; min-width: 0; }
  .conversations-compact-history label span { color: var(--muted); font-size: 12px; }
  .conversations-compact-history select {
    width: 100%;
    min-width: 0;
    min-height: 34px;
    padding: 5px 8px;
    border: 1px solid var(--border);
    border-radius: 9px;
    background: var(--surface);
    color: var(--text);
  }
  .conversations-compact-history > div {
    display: flex;
    align-items: center;
    gap: 5px;
  }
  .conversations-new,
  .conversations-thread-list,
  .conversations-privacy-hint { display: none; }
  .conversations-main {
    padding: 12px 0 14px;
    overflow: visible;
  }
  .conversations-facts { grid-template-columns: repeat(2, minmax(0, 1fr)); }
  .conversations-compose { padding: 12px; }
}
</style>
