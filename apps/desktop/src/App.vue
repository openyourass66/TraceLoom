<script setup lang="ts">
import { invoke } from '@tauri-apps/api/core'
import {
  computed,
  nextTick,
  onBeforeUnmount,
  onMounted,
  ref,
  watch,
} from 'vue'
import MarkdownEditor from './MarkdownEditor.vue'
import {
  createEntry,
  exportEntries,
  getEntry,
  importEntries,
  isWorkspaceError,
  listEntries,
  restoreEntry,
  trashEntry,
  updateEntry,
  workspaceErrorText,
  type Entry,
  type EntryKind,
  type EntrySummary,
  type EntryUpdateData,
  type EntryWriteData,
  type ExportOutcome,
  type ImportOutcome,
  type ImportStatus,
} from './workspace'

const BACKEND_STATUSES = ['starting', 'ready', 'failed', 'stopped'] as const
const POLL_INTERVAL_MS = 1000

type BackendStatus = (typeof BACKEND_STATUSES)[number]
type ViewMode = 'active' | 'trash'
type FeedbackTone = 'info' | 'success' | 'error'

interface Draft {
  id: string | null
  kind: EntryKind
  title: string
  body: string
  eventDate: string
  category: string
  tagsText: string
  private: boolean
  version: number | null
  deletedAt: string | null
  createdAt: string | null
  updatedAt: string | null
}

interface DraftSnapshot {
  kind: EntryKind
  title: string
  body: string
  eventDate: string
  category: string
  tagsText: string
  private: boolean
}

interface Feedback {
  text: string
  tone: FeedbackTone
}

const statusMessages: Record<BackendStatus, string> = {
  starting: '正在启动本地服务…',
  ready: '本地服务已就绪',
  failed: '本地服务未能启动',
  stopped: '本地服务已停止',
}

const importStatusLabels: Record<ImportStatus, string> = {
  imported: '已导入',
  duplicate: '已存在',
  restore_needed: '需恢复',
  failed: '失败',
}

const importErrorText: Record<string, string> = {
  invalid_path: '文件路径不可用。',
  unsupported_extension: '请选择 Markdown 或 TXT 文件。',
  not_a_file: '没有找到该文件。',
  read_failed: '无法读取该文件。',
  file_too_large: '文件超过 10 MiB。',
  content_too_large: '文件正文过长。',
  invalid_encoding: '文件不是有效的 UTF-8 文本。',
  original_conflict: '现有原件的字节与校验和不符。',
  original_write_failed: '无法保存原件，可重试导入。',
  transaction_failed: '无法保存条目，可重试导入。',
}

const status = ref<BackendStatus>('starting')
const message = computed(() => statusMessages[status.value])
const guidance = computed(() =>
  status.value === 'failed' || status.value === 'stopped'
    ? '请关闭后重新打开知迹。'
    : '',
)
const isReady = computed(() => status.value === 'ready')

const view = ref<ViewMode>('active')
const activeEntries = ref<EntrySummary[]>([])
const trashedEntries = ref<EntrySummary[]>([])
const listLoading = ref(false)
const listError = ref('')

const selectedId = ref<string | null>(null)
const draft = ref<Draft | null>(null)
const baseline = ref<DraftSnapshot | null>(null)
const trashedEntry = ref<Entry | null>(null)
const editorDocumentKey = ref('')
const entryLoading = ref(false)
const editorError = ref('')
const conflictMessage = ref('')

const saving = ref(false)
const trashing = ref(false)
const restoringId = ref<string | null>(null)
const importBusy = ref(false)
const exportBusy = ref(false)
const restoringImportId = ref<string | null>(null)
const restoredImportIds = ref<string[]>([])

const feedback = ref<Feedback | null>(null)
const titleInput = ref<HTMLInputElement | null>(null)
const importButton = ref<HTMLButtonElement | null>(null)
const importDialogOpen = ref(false)
const importResults = ref<ImportOutcome[] | null>(null)
const importDialogResults = computed(() => importResults.value ?? [])
const importDialogRef = ref<HTMLElement | null>(null)
const importCloseRef = ref<HTMLButtonElement | null>(null)
const confirmDialog = ref<HTMLDialogElement | null>(null)
const confirmation = ref({ title: '', text: '', action: '' })

let lastFocus: HTMLElement | null = null
let resolveConfirmation: ((accepted: boolean) => void) | undefined
let timer: ReturnType<typeof setTimeout> | undefined
let disposed = false
let entryRequest = 0
let listRequest = 0
let documentSequence = 0

const visibleEntries = computed(() =>
  view.value === 'active' ? activeEntries.value : trashedEntries.value,
)

const hasConflict = computed(() => conflictMessage.value !== '')

const isDirty = computed(() => {
  if (!draft.value) {
    return false
  }
  if (!baseline.value) {
    return true
  }
  return !snapshotsEqual(snapshotDraft(draft.value), baseline.value)
})

const saveStateText = computed(() => {
  if (!draft.value) {
    return ''
  }
  if (hasConflict.value) {
    return '版本冲突'
  }
  if (isDirty.value) {
    return '未保存'
  }
  return draft.value.id ? '已保存' : '未填写'
})

const canSave = computed(
  () =>
    Boolean(draft.value) &&
    isReady.value &&
    !saving.value &&
    !hasConflict.value &&
    Boolean(draft.value?.title.trim()),
)

const canTrash = computed(
  () =>
    Boolean(draft.value?.id) &&
    draft.value?.version !== null &&
    isReady.value &&
    !saving.value &&
    !trashing.value,
)

const canRestoreSelected = computed(
  () =>
    Boolean(trashedEntry.value) &&
    isReady.value &&
    !saving.value &&
    !restoringId.value,
)

function isBackendStatus(value: unknown): value is BackendStatus {
  return (
    typeof value === 'string' &&
    (BACKEND_STATUSES as readonly string[]).includes(value)
  )
}

async function pollStatus(): Promise<void> {
  if (disposed) {
    return
  }

  try {
    const next = await invoke<unknown>('backend_status')
    if (!disposed && isBackendStatus(next)) {
      status.value = next
    }
  } catch {
    if (!disposed) {
      status.value = 'failed'
    }
  } finally {
    if (!disposed) {
      timer = setTimeout(pollStatus, POLL_INTERVAL_MS)
    }
  }
}

function setFeedback(text: string, tone: FeedbackTone = 'info'): void {
  feedback.value = { text, tone }
}

function localToday(): string {
  const now = new Date()
  const year = now.getFullYear()
  const month = String(now.getMonth() + 1).padStart(2, '0')
  const day = String(now.getDate()).padStart(2, '0')
  return `${year}-${month}-${day}`
}

function formatLocalDate(value: string): string {
  const parsed = new Date(value)
  if (Number.isNaN(parsed.getTime())) {
    return ''
  }
  const year = parsed.getFullYear()
  const month = String(parsed.getMonth() + 1).padStart(2, '0')
  const day = String(parsed.getDate()).padStart(2, '0')
  return `${year}-${month}-${day}`
}

function entryMeta(entry: EntrySummary): string {
  const parts = [entry.kind === 'journal' ? '日记' : '笔记']
  if (entry.event_date) {
    parts.push(entry.event_date)
  } else {
    const created = formatLocalDate(entry.created_at)
    if (created) {
      parts.push(`创建于 ${created}`)
    }
  }
  if (entry.private) {
    parts.push('私密')
  }
  return parts.join(' · ')
}

function emptyDraft(kind: EntryKind): Draft {
  return {
    id: null,
    kind,
    title: '',
    body: '',
    eventDate: kind === 'journal' ? localToday() : '',
    category: '',
    tagsText: '',
    private: false,
    version: null,
    deletedAt: null,
    createdAt: null,
    updatedAt: null,
  }
}

function draftFromEntry(entry: Entry): Draft {
  return {
    id: entry.id,
    kind: entry.kind,
    title: entry.title,
    body: entry.body,
    eventDate: entry.event_date ?? '',
    category: entry.category ?? '',
    tagsText: entry.tags.join('，'),
    private: entry.private,
    version: entry.version,
    deletedAt: entry.deleted_at,
    createdAt: entry.created_at,
    updatedAt: entry.updated_at,
  }
}

function snapshotDraft(current: Draft): DraftSnapshot {
  return {
    kind: current.kind,
    title: current.title,
    body: current.body,
    eventDate: current.eventDate,
    category: current.category,
    tagsText: current.tagsText,
    private: current.private,
  }
}

function snapshotsEqual(left: DraftSnapshot, right: DraftSnapshot): boolean {
  return (
    left.kind === right.kind &&
    left.title === right.title &&
    left.body === right.body &&
    left.eventDate === right.eventDate &&
    left.category === right.category &&
    left.tagsText === right.tagsText &&
    left.private === right.private
  )
}

function nextDocumentKey(): string {
  documentSequence += 1
  return `document-${documentSequence}`
}

function parseTags(value: string): string[] {
  const seen = new Set<string>()
  const tags: string[] = []
  for (const part of value.split(/[,，]/)) {
    const tag = part.trim()
    if (tag && !seen.has(tag)) {
      seen.add(tag)
      tags.push(tag)
    }
  }
  return tags
}

function writeData(current: Draft): EntryWriteData {
  return {
    kind: current.kind,
    title: current.title.trim(),
    body: current.body,
    event_date: current.eventDate || null,
    category: current.category.trim() || null,
    tags: parseTags(current.tagsText),
    private: current.private,
  }
}

function describeError(error: unknown): string {
  const text = workspaceErrorText(error).trim()
  if (!text) {
    return '请稍后重试。'
  }
  if (text.includes('VERSION_CONFLICT')) {
    return '条目已在别处更新。'
  }
  if (text.includes('PRIVATE_CONFIRMATION_REQUIRED')) {
    return '需要确认是否包含私密条目。'
  }
  return text
}

function describeImportDetail(result: ImportOutcome): string {
  switch (result.status) {
    case 'imported':
      return '已加入活动条目。'
    case 'duplicate':
      return '资料库中已有相同内容。'
    case 'restore_needed':
      return '原条目位于废纸篓中。'
    case 'failed':
      return importErrorText[result.detail ?? ''] ?? '未能导入该文件。'
  }
}

function describeExport(result: ExportOutcome): string {
  const suffix = result.path ? `：${result.path}` : ''
  return `已导出 ${result.entries} 条条目、${result.originals} 个原件${suffix}`
}

function askConfirmation(title: string, text: string, action: string): Promise<boolean> {
  const dialog = confirmDialog.value
  if (!dialog || resolveConfirmation) {
    return Promise.resolve(false)
  }
  confirmation.value = { title, text, action }
  return new Promise((resolve) => {
    resolveConfirmation = resolve
    void nextTick(() => {
      dialog.returnValue = ''
      dialog.showModal()
    })
  })
}

function finishConfirmation(): void {
  const resolve = resolveConfirmation
  resolveConfirmation = undefined
  resolve?.(confirmDialog.value?.returnValue === 'confirm')
}

async function confirmDiscardIfNeeded(action: string): Promise<boolean> {
  const current = draft.value
  if (!current) {
    return true
  }
  if (!isDirty.value && !hasConflict.value) {
    return true
  }
  const label = current.title.trim() ? `「${current.title.trim()}」` : '当前草稿'
  return askConfirmation(
    '丢弃修改',
    `${action}会丢弃${label}中未保存的修改。`,
    '丢弃修改',
  )
}

function cancelEntryLoad(): void {
  entryRequest += 1
  entryLoading.value = false
}

function clearEditor(): void {
  cancelEntryLoad()
  draft.value = null
  baseline.value = null
  trashedEntry.value = null
  selectedId.value = null
  conflictMessage.value = ''
  editorError.value = ''
  editorDocumentKey.value = ''
}

async function refreshLists(): Promise<void> {
  if (status.value !== 'ready') {
    return
  }

  const request = ++listRequest
  listLoading.value = true
  const [activeResult, trashResult] = await Promise.allSettled([
    listEntries(false),
    listEntries(true),
  ])
  if (request !== listRequest) {
    return
  }

  let failed = false
  if (activeResult.status === 'fulfilled') {
    activeEntries.value = activeResult.value
  } else {
    failed = true
  }
  if (trashResult.status === 'fulfilled') {
    trashedEntries.value = trashResult.value
  } else {
    failed = true
  }
  listError.value = failed ? '条目列表暂时无法更新。' : ''
  listLoading.value = false
}

async function openActiveEntry(id: string): Promise<void> {
  const request = ++entryRequest
  selectedId.value = id
  entryLoading.value = true
  draft.value = null
  baseline.value = null
  trashedEntry.value = null
  conflictMessage.value = ''
  editorError.value = ''
  editorDocumentKey.value = nextDocumentKey()

  try {
    const entry = await getEntry(id)
    if (request !== entryRequest || selectedId.value !== id) {
      return
    }
    draft.value = draftFromEntry(entry)
    baseline.value = snapshotDraft(draft.value)
    editorDocumentKey.value = nextDocumentKey()
  } catch (error) {
    if (request !== entryRequest) {
      return
    }
    editorError.value = `无法载入条目：${describeError(error)}`
  } finally {
    if (request === entryRequest) {
      entryLoading.value = false
    }
  }
}

async function openTrashedEntry(id: string): Promise<void> {
  const request = ++entryRequest
  selectedId.value = id
  entryLoading.value = true
  draft.value = null
  baseline.value = null
  trashedEntry.value = null
  conflictMessage.value = ''
  editorError.value = ''
  editorDocumentKey.value = ''

  try {
    const entry = await getEntry(id)
    if (request !== entryRequest || selectedId.value !== id) {
      return
    }
    trashedEntry.value = entry
  } catch (error) {
    if (request !== entryRequest) {
      return
    }
    editorError.value = `无法载入废纸篓条目：${describeError(error)}`
  } finally {
    if (request === entryRequest) {
      entryLoading.value = false
    }
  }
}

function startNewDraft(kind: EntryKind): void {
  cancelEntryLoad()
  view.value = 'active'
  const next = emptyDraft(kind)
  draft.value = next
  baseline.value = snapshotDraft(next)
  trashedEntry.value = null
  selectedId.value = null
  conflictMessage.value = ''
  editorError.value = ''
  editorDocumentKey.value = nextDocumentKey()
  void nextTick(() => titleInput.value?.focus())
}

async function requestNewEntry(): Promise<void> {
  if (!(await confirmDiscardIfNeeded('新建条目'))) {
    return
  }
  startNewDraft('note')
}

async function switchView(next: ViewMode): Promise<void> {
  if (next === view.value) {
    return
  }
  if (!(await confirmDiscardIfNeeded(next === 'trash' ? '打开废纸篓' : '返回活动条目'))) {
    return
  }
  view.value = next
  clearEditor()
  if (next === 'trash' && isReady.value) {
    void refreshLists()
  }
}

async function selectEntry(entry: EntrySummary): Promise<void> {
  if (view.value !== 'active' || !isReady.value) {
    return
  }
  if (draft.value?.id === entry.id) {
    return
  }
  if (!(await confirmDiscardIfNeeded('打开其他条目'))) {
    return
  }
  void openActiveEntry(entry.id)
}

async function selectTrashedEntry(entry: EntrySummary): Promise<void> {
  if (view.value !== 'trash' || !isReady.value) {
    return
  }
  if (trashedEntry.value?.id === entry.id) {
    return
  }
  if (!(await confirmDiscardIfNeeded('查看其他废纸篓条目'))) {
    return
  }
  void openTrashedEntry(entry.id)
}

function handleKindChange(): void {
  if (!draft.value) {
    return
  }
  if (draft.value.kind === 'journal' && !draft.value.eventDate) {
    draft.value.eventDate = localToday()
  }
}

function applySavedEntry(
  target: Draft,
  entry: Entry,
  savedSnapshot: DraftSnapshot,
  adoptContent: boolean,
): void {
  target.id = entry.id
  target.version = entry.version
  target.createdAt = entry.created_at
  target.updatedAt = entry.updated_at
  target.deletedAt = entry.deleted_at

  if (adoptContent) {
    target.kind = entry.kind
    target.title = entry.title
    target.body = entry.body
    target.eventDate = entry.event_date ?? ''
    target.category = entry.category ?? ''
    target.tagsText = entry.tags.join('，')
    target.private = entry.private
    baseline.value = snapshotDraft(target)
  } else {
    baseline.value = savedSnapshot
  }
}

async function saveDraft(): Promise<void> {
  const target = draft.value
  if (!target || saving.value) {
    return
  }
  if (!target.title.trim()) {
    setFeedback('请填写标题。', 'error')
    titleInput.value?.focus()
    return
  }
  if (!isReady.value) {
    setFeedback('本地服务暂不可用，修改已保留在本页。', 'error')
    return
  }
  if (hasConflict.value) {
    setFeedback('请先重新加载服务器版本，再继续保存。', 'error')
    return
  }

  const savedSnapshot = snapshotDraft(target)
  const wasNew = target.id === null
  saving.value = true
  setFeedback('正在保存…')

  try {
    let saved: Entry
    if (target.id === null) {
      saved = await createEntry(writeData(target))
    } else {
      const expectedVersion = target.version
      if (expectedVersion === null) {
        setFeedback('缺少条目版本，请重新载入后再保存。', 'error')
        return
      }
      const payload: EntryUpdateData = {
        ...writeData(target),
        expected_version: expectedVersion,
      }
      saved = await updateEntry(target.id, payload)
    }

    if (draft.value === target) {
      const unchangedSinceSave = snapshotsEqual(
        snapshotDraft(target),
        savedSnapshot,
      )
      applySavedEntry(target, saved, savedSnapshot, unchangedSinceSave)
      selectedId.value = saved.id
      conflictMessage.value = ''
    }

    await refreshLists()
    const kindLabel = saved.kind === 'journal' ? '日记' : '笔记'
    setFeedback(
      `${wasNew ? '已创建' : '已保存'}${kindLabel}「${saved.title}」。`,
      'success',
    )
  } catch (error) {
    if (isWorkspaceError(error, 'VERSION_CONFLICT')) {
      if (draft.value === target) {
        conflictMessage.value =
          '服务器上已有较新的版本。你的修改仍保留在此处，旧版本没有被覆盖。'
      }
      setFeedback('保存冲突：你的修改仍保留在编辑器中。', 'error')
    } else {
      setFeedback(`保存失败：${describeError(error)}`, 'error')
    }
  } finally {
    saving.value = false
  }
}

async function trashCurrent(): Promise<void> {
  const target = draft.value
  if (!target || target.id === null || target.version === null || trashing.value) {
    return
  }
  if (!isReady.value) {
    setFeedback('本地服务暂不可用，修改已保留在本页。', 'error')
    return
  }
  if (hasConflict.value) {
    setFeedback('请先重新加载服务器版本，再继续操作。', 'error')
    return
  }

  const label = target.title.trim() ? `「${target.title.trim()}」` : '当前条目'
  const discardNote = isDirty.value ? '\n\n当前未保存的修改也会丢弃。' : ''
  if (
    !(await askConfirmation(
      '移至废纸篓',
      `将${label}移至废纸篓？${discardNote}\n\n之后可在废纸篓中恢复。`,
      '移至废纸篓',
    ))
  ) {
    return
  }

  trashing.value = true
  try {
    await trashEntry(target.id, target.version)
    if (draft.value === target) {
      clearEditor()
    }
    await refreshLists()
    setFeedback(`已将${label}移至废纸篓。`, 'success')
  } catch (error) {
    if (isWorkspaceError(error, 'VERSION_CONFLICT')) {
      if (draft.value === target) {
        conflictMessage.value =
          '服务器上已有较新的版本。你的修改仍保留在此处，旧版本没有被覆盖。'
      }
      setFeedback('移至废纸篓失败：条目已在别处更新。', 'error')
    } else {
      setFeedback(`移至废纸篓失败：${describeError(error)}`, 'error')
    }
  } finally {
    trashing.value = false
  }
}

async function reloadAfterConflict(): Promise<void> {
  const id = draft.value?.id
  if (!id) {
    return
  }
  if (
    !(await askConfirmation(
      '重新加载条目',
      '重新加载会丢弃你当前未保存的修改，并显示已保存的最新版本。',
      '重新加载',
    ))
  ) {
    return
  }
  conflictMessage.value = ''
  await openActiveEntry(id)
  if (!editorError.value && draft.value) {
    setFeedback('已重新载入服务器版本。')
  }
}

async function handleRestoreEntry(entry: EntrySummary): Promise<void> {
  if (!isReady.value || restoringId.value) {
    return
  }

  restoringId.value = entry.id
  try {
    await restoreEntry(entry.id, entry.version)
    if (selectedId.value === entry.id) {
      cancelEntryLoad()
      trashedEntry.value = null
      selectedId.value = null
      editorError.value = ''
    }
    await refreshLists()
    setFeedback(`已恢复「${entry.title || '未命名条目'}」。`, 'success')
  } catch (error) {
    if (isWorkspaceError(error, 'VERSION_CONFLICT')) {
      await refreshLists()
      if (selectedId.value === entry.id) {
        void openTrashedEntry(entry.id)
      }
      setFeedback('恢复失败：条目已在别处更新，列表已刷新。', 'error')
    } else {
      setFeedback(`恢复失败：${describeError(error)}`, 'error')
    }
  } finally {
    restoringId.value = null
  }
}

function restoreSelectedTrash(): void {
  const current = trashedEntry.value
  if (!current) {
    return
  }
  void handleRestoreEntry(current)
}

function retryActiveEntry(): void {
  const id = selectedId.value
  if (id) {
    void openActiveEntry(id)
  }
}

function retryTrashedEntry(): void {
  const id = selectedId.value
  if (id) {
    void openTrashedEntry(id)
  }
}

function openImportDialog(results: ImportOutcome[]): void {
  lastFocus =
    document.activeElement instanceof HTMLElement ? document.activeElement : null
  importResults.value = results
  importDialogOpen.value = true
  void nextTick(() => importCloseRef.value?.focus())
}

function closeImportDialog(): void {
  importDialogOpen.value = false
  importResults.value = null
  void nextTick(() => {
    if (lastFocus?.isConnected) {
      lastFocus.focus()
    } else {
      importButton.value?.focus()
    }
  })
}

function trapDialogFocus(event: KeyboardEvent): void {
  if (event.key !== 'Tab') {
    return
  }
  const dialog = importDialogRef.value
  if (!dialog) {
    return
  }
  const focusable = Array.from(
    dialog.querySelectorAll<HTMLElement>(
      'button:not(:disabled), input:not(:disabled), select:not(:disabled), textarea:not(:disabled), [href], [tabindex]:not([tabindex="-1"])',
    ),
  )
  if (focusable.length === 0) {
    return
  }
  const first = focusable[0]
  const last = focusable[focusable.length - 1]
  if (event.shiftKey && document.activeElement === first) {
    event.preventDefault()
    last.focus()
  } else if (!event.shiftKey && document.activeElement === last) {
    event.preventDefault()
    first.focus()
  }
}

function handleWindowKeydown(event: KeyboardEvent): void {
  if (event.key === 'Escape' && importDialogOpen.value) {
    closeImportDialog()
  }
}

async function handleImport(): Promise<void> {
  if (!isReady.value || importBusy.value) {
    return
  }

  importBusy.value = true
  setFeedback('正在选择要导入的文本文件…')
  try {
    const results = await importEntries()
    if (results === null) {
      setFeedback('已取消导入。')
      return
    }
    if (results.length === 0) {
      setFeedback('没有文件被导入。')
      return
    }

    restoredImportIds.value = []
    await refreshLists()
    openImportDialog(results)
    const failed = results.filter((result) => result.status === 'failed').length
    if (failed > 0) {
      setFeedback(`导入完成：${results.length} 个文件，${failed} 个失败。`, 'error')
    } else {
      setFeedback(`导入完成：共处理 ${results.length} 个文件。`, 'success')
    }
  } catch (error) {
    setFeedback(`导入未完成：${describeError(error)}`, 'error')
  } finally {
    importBusy.value = false
  }
}

async function handleOpenImportedEntry(result: ImportOutcome): Promise<void> {
  if (!result.id) {
    return
  }
  if (!(await confirmDiscardIfNeeded('打开导入的条目'))) {
    return
  }
  closeImportDialog()
  cancelEntryLoad()
  view.value = 'active'
  void openActiveEntry(result.id)
}

async function handleRestoreImportedEntry(
  result: ImportOutcome,
): Promise<void> {
  if (!result.id || !isReady.value || restoringImportId.value) {
    return
  }

  const id = result.id
  restoringImportId.value = id
  try {
    let version = result.version
    if (version === null) {
      const entry = await getEntry(id)
      version = entry.version
    }
    if (version === null) {
      setFeedback('恢复失败：缺少条目版本。', 'error')
      return
    }
    await restoreEntry(id, version)
    if (!restoredImportIds.value.includes(id)) {
      restoredImportIds.value = [...restoredImportIds.value, id]
    }
    await refreshLists()
    setFeedback(`已恢复「${result.name}」。`, 'success')
  } catch (error) {
    if (isWorkspaceError(error, 'VERSION_CONFLICT')) {
      setFeedback('恢复失败：条目版本已变化，请重新导入或刷新列表。', 'error')
    } else {
      setFeedback(`恢复失败：${describeError(error)}`, 'error')
    }
  } finally {
    restoringImportId.value = null
  }
}

function isImportRestored(result: ImportOutcome): boolean {
  return result.id !== null && restoredImportIds.value.includes(result.id)
}

function confirmPrivateExport(privateCount?: number): Promise<boolean> {
  const count = privateCount === undefined ? '存在私密条目' : `有 ${privateCount} 条私密条目`
  return askConfirmation(
    '导出私密条目',
    `资料库中${count}。导出的 ZIP 文件未经加密，请确认保存位置。`,
    '继续导出',
  )
}

async function handleExport(): Promise<void> {
  if (!isReady.value || exportBusy.value) {
    return
  }

  let includePrivate = false
  const privateCount = activeEntries.value.filter(
    (entry) => entry.private,
  ).length
  if (privateCount > 0) {
    includePrivate = await confirmPrivateExport(privateCount)
    if (!includePrivate) {
      setFeedback('已取消导出。')
      return
    }
  }

  exportBusy.value = true
  setFeedback(includePrivate ? '正在导出（含私密条目）…' : '正在导出非私密条目…')

  try {
    const result = await exportEntries(includePrivate)
    if (result === null) {
      setFeedback('已取消导出。')
      return
    }
    setFeedback(describeExport(result), 'success')
  } catch (error) {
    if (isWorkspaceError(error, 'PRIVATE_CONFIRMATION_REQUIRED')) {
      const retry = await confirmPrivateExport()
      if (!retry) {
        setFeedback('已取消导出。')
        return
      }
      try {
        const result = await exportEntries(true)
        if (result === null) {
          setFeedback('已取消导出。')
          return
        }
        setFeedback(describeExport(result), 'success')
      } catch (retryError) {
        setFeedback(`导出失败：${describeError(retryError)}`, 'error')
      }
    } else {
      setFeedback(`导出失败：${describeError(error)}`, 'error')
    }
  } finally {
    exportBusy.value = false
  }
}

watch(status, (next) => {
  if (next === 'ready') {
    void refreshLists()
  }
})

onMounted(() => {
  window.addEventListener('keydown', handleWindowKeydown)
  void pollStatus()
})

onBeforeUnmount(() => {
  disposed = true
  window.removeEventListener('keydown', handleWindowKeydown)
  if (timer !== undefined) {
    clearTimeout(timer)
    timer = undefined
  }
})
</script>

<template>
  <div class="app-shell">
    <header class="topbar">
      <div class="topbar__identity">
        <h1 class="brand">知迹</h1>
        <div
          class="app-status"
          role="status"
          aria-live="polite"
          aria-atomic="true"
          :title="guidance || message"
        >
          <span
            class="app-status__dot"
            :class="`app-status__dot--${status}`"
            aria-hidden="true"
          ></span>
          <span class="app-status__text">{{ message }}</span>
        </div>
      </div>

      <div class="topbar__actions">
        <button
          ref="importButton"
          type="button"
          class="button"
          :disabled="!isReady || importBusy"
          :aria-busy="importBusy"
          :title="!isReady ? '本地服务不可用' : undefined"
          @click="handleImport"
        >
          导入文本
        </button>
        <button
          type="button"
          class="button"
          :disabled="!isReady || exportBusy"
          :aria-busy="exportBusy"
          :title="!isReady ? '本地服务不可用' : undefined"
          @click="handleExport"
        >
          导出资料库
        </button>
      </div>
    </header>

    <div
      class="feedback-region"
      :class="{ 'feedback-region--active': feedback }"
      role="status"
      aria-live="polite"
      aria-atomic="true"
    >
      <p
        v-if="feedback"
        class="feedback"
        :class="`feedback--${feedback.tone}`"
      >
        {{ feedback.text }}
      </p>
    </div>

    <div class="workspace">
      <aside class="sidebar" aria-label="条目导航">
        <div class="sidebar__top">
          <button
            type="button"
            class="button button--primary sidebar__new"
            @click="requestNewEntry"
          >
            新建条目
          </button>

          <div class="scope-tabs" role="group" aria-label="条目范围">
            <button
              type="button"
              class="scope-tabs__button"
              :aria-pressed="view === 'active'"
              @click="switchView('active')"
            >
              活动
            </button>
            <button
              type="button"
              class="scope-tabs__button"
              :aria-pressed="view === 'trash'"
              @click="switchView('trash')"
            >
              废纸篓
            </button>
          </div>
        </div>

        <div class="sidebar__list">
          <div v-if="listError" class="sidebar__error" role="alert">
            <span>{{ listError }}</span>
            <button
              type="button"
              class="button button--small"
              :disabled="!isReady || listLoading"
              @click="refreshLists"
            >
              重试
            </button>
          </div>

          <p
            v-if="listLoading && visibleEntries.length === 0"
            class="sidebar__message"
            aria-live="polite"
          >
            正在载入条目…
          </p>
          <p
            v-else-if="!isReady && visibleEntries.length === 0"
            class="sidebar__message"
            aria-live="polite"
          >
            {{
              status === 'starting'
                ? '正在等待本地服务…'
                : '本地服务不可用，条目列表暂不可用。'
            }}
          </p>
          <p
            v-else-if="!listLoading && visibleEntries.length === 0"
            class="sidebar__message"
          >
            {{ view === 'active' ? '还没有活动条目。' : '废纸篓为空。' }}
          </p>

          <ul class="entry-list">
            <li
              v-for="entry in visibleEntries"
              :key="entry.id"
              class="entry-item"
            >
              <button
                type="button"
                class="entry-item__open"
                :aria-current="selectedId === entry.id ? 'true' : undefined"
                :disabled="!isReady"
                :title="entry.title || '未命名条目'"
                @click="
                  view === 'active'
                    ? selectEntry(entry)
                    : selectTrashedEntry(entry)
                "
              >
                <span class="entry-item__title">{{
                  entry.title || '未命名条目'
                }}</span>
                <span class="entry-item__meta">{{ entryMeta(entry) }}</span>
              </button>

              <button
                v-if="view === 'trash'"
                type="button"
                class="button button--small entry-item__restore"
                :disabled="!isReady || restoringId !== null"
                :aria-busy="restoringId === entry.id"
                @click="handleRestoreEntry(entry)"
              >
                恢复
              </button>
            </li>
          </ul>
        </div>
      </aside>

      <main class="editor-pane">
        <template v-if="view === 'active'">
          <div
            v-if="entryLoading"
            class="pane-state"
            aria-busy="true"
            aria-live="polite"
          >
            正在载入条目…
          </div>

          <div v-else-if="editorError" class="pane-state pane-state--error" role="alert">
            <p>{{ editorError }}</p>
            <button
              type="button"
              class="button"
              :disabled="!isReady"
              @click="retryActiveEntry"
            >
              重试
            </button>
          </div>

          <div v-else-if="!draft" class="empty-state">
            <h2 id="active-editor-heading">活动条目</h2>
            <p>从左侧选择条目，或新建一条笔记或日记。</p>
          </div>

          <section v-else class="editor" aria-labelledby="active-editor-heading">
            <div class="editor__header">
              <div class="editor__heading">
                <h2 id="active-editor-heading">
                  {{ draft.id ? '编辑条目' : '新建条目' }}
                </h2>
                <p
                  class="editor__state"
                  :class="{ 'editor__state--warning': hasConflict }"
                >
                  {{ saveStateText }}
                </p>
              </div>
              <div class="editor__actions">
                <button
                  v-if="draft.id"
                  type="button"
                  class="button button--danger"
                  :disabled="!canTrash"
                  :aria-busy="trashing"
                  @click="trashCurrent"
                >
                  移至废纸篓
                </button>
                <button
                  type="submit"
                  form="entry-form"
                  class="button button--primary"
                  :disabled="!canSave"
                  :aria-busy="saving"
                >
                  保存
                </button>
              </div>
            </div>

            <p v-if="!isReady" class="notice notice--info" role="status">
              本地服务当前不可用。你仍可在这里整理草稿，修改会保留在本页，服务恢复后再保存。
            </p>

            <div
              v-if="conflictMessage"
              class="notice notice--error"
              role="alert"
            >
              <span>{{ conflictMessage }}</span>
              <button
                type="button"
                class="button button--small"
                :disabled="!isReady"
                @click="reloadAfterConflict"
              >
                重新加载
              </button>
            </div>

            <form
              id="entry-form"
              class="entry-form"
              @submit.prevent="saveDraft"
            >
              <div class="field field--title">
                <label for="entry-title">标题</label>
                <input
                  id="entry-title"
                  ref="titleInput"
                  v-model="draft.title"
                  type="text"
                  maxlength="300"
                  autocomplete="off"
                />
              </div>

              <div class="field field--kind">
                <label for="entry-kind">类型</label>
                <select
                  id="entry-kind"
                  v-model="draft.kind"
                  @change="handleKindChange"
                >
                  <option value="note">笔记</option>
                  <option value="journal">日记</option>
                </select>
              </div>

              <div class="field field--date">
                <label for="entry-event-date">事件日期</label>
                <input
                  id="entry-event-date"
                  v-model="draft.eventDate"
                  type="date"
                />
                <p class="field__hint">
                  {{
                    draft.kind === 'journal'
                      ? '新日记默认今天，可修改。'
                      : '笔记可以不填日期。'
                  }}
                </p>
              </div>

              <div class="field field--category">
                <label for="entry-category">分类</label>
                <input
                  id="entry-category"
                  v-model="draft.category"
                  type="text"
                  maxlength="100"
                  autocomplete="off"
                />
              </div>

              <div class="field field--private">
                <label class="checkbox-field" for="entry-private">
                  <input
                    id="entry-private"
                    v-model="draft.private"
                    type="checkbox"
                    aria-describedby="entry-private-hint"
                  />
                  <span>私密</span>
                </label>
                <p id="entry-private-hint" class="field__hint">
                  导出前会再次确认。
                </p>
              </div>

              <div class="field field--tags">
                <label for="entry-tags">标签</label>
                <input
                  id="entry-tags"
                  v-model="draft.tagsText"
                  type="text"
                  autocomplete="off"
                  placeholder="用逗号或中文逗号分隔"
                  aria-describedby="entry-tags-hint"
                />
                <p id="entry-tags-hint" class="field__hint">
                  例如：阅读，项目
                </p>
              </div>

              <div class="field field--body">
                <span id="entry-body-label" class="field__label">正文</span>
                <div
                  class="body-editor"
                  role="group"
                  aria-labelledby="entry-body-label"
                >
                  <MarkdownEditor
                    v-model="draft.body"
                    :document-key="editorDocumentKey"
                  />
                </div>
              </div>
            </form>
          </section>
        </template>

        <template v-else>
          <div
            v-if="entryLoading"
            class="pane-state"
            aria-busy="true"
            aria-live="polite"
          >
            正在载入废纸篓条目…
          </div>

          <div v-else-if="editorError" class="pane-state pane-state--error" role="alert">
            <p>{{ editorError }}</p>
            <button
              type="button"
              class="button"
              :disabled="!isReady"
              @click="retryTrashedEntry"
            >
              重试
            </button>
          </div>

          <div v-else-if="!trashedEntry" class="empty-state">
            <h2>废纸篓</h2>
            <p>从左侧选择条目查看，或在列表中选择恢复。</p>
          </div>

          <section v-else class="editor trash-editor" aria-labelledby="trash-heading">
            <div class="editor__header">
              <div class="editor__heading">
                <h2 id="trash-heading">{{ trashedEntry.title || '未命名条目' }}</h2>
                <p class="editor__state">
                  {{
                    trashedEntry.deleted_at
                      ? `删除于 ${formatLocalDate(trashedEntry.deleted_at)}`
                      : '已移至废纸篓'
                  }}
                </p>
              </div>
              <div class="editor__actions">
                <button
                  type="button"
                  class="button button--primary"
                  :disabled="!canRestoreSelected"
                  :aria-busy="restoringId === trashedEntry.id"
                  @click="restoreSelectedTrash"
                >
                  恢复此条目
                </button>
              </div>
            </div>

            <p class="notice notice--info" role="status">
              废纸篓中的条目不可编辑。恢复后可在编辑区继续修改。
            </p>

            <dl class="trash-meta">
              <div>
                <dt>类型</dt>
                <dd>{{ trashedEntry.kind === 'journal' ? '日记' : '笔记' }}</dd>
              </div>
              <div>
                <dt>事件日期</dt>
                <dd>{{ trashedEntry.event_date || '未填写' }}</dd>
              </div>
              <div>
                <dt>分类</dt>
                <dd>{{ trashedEntry.category || '未填写' }}</dd>
              </div>
              <div>
                <dt>标签</dt>
                <dd>
                  {{ trashedEntry.tags.length ? trashedEntry.tags.join('，') : '无' }}
                </dd>
              </div>
              <div>
                <dt>私密</dt>
                <dd>{{ trashedEntry.private ? '是' : '否' }}</dd>
              </div>
            </dl>

            <pre v-if="trashedEntry.body" class="trash-body">{{
              trashedEntry.body
            }}</pre>
            <p v-else class="trash-body trash-body--empty">正文为空。</p>
          </section>
        </template>
      </main>
    </div>

    <dialog
      ref="confirmDialog"
      class="confirmation-dialog"
      aria-labelledby="confirmation-title"
      aria-describedby="confirmation-text"
      @close="finishConfirmation"
    >
      <form method="dialog">
        <div class="dialog__header">
          <h2 id="confirmation-title">{{ confirmation.title }}</h2>
        </div>
        <div class="dialog__body">
          <p id="confirmation-text">{{ confirmation.text }}</p>
        </div>
        <div class="confirmation-dialog__actions">
          <button class="button" value="cancel" autofocus>取消</button>
          <button class="button button--primary" value="confirm">{{ confirmation.action }}</button>
        </div>
      </form>
    </dialog>

    <div
      v-if="importDialogOpen && importResults"
      class="dialog-backdrop"
      @click.self="closeImportDialog"
    >
      <div
        ref="importDialogRef"
        class="dialog"
        role="dialog"
        aria-modal="true"
        aria-labelledby="import-dialog-title"
        tabindex="-1"
        @keydown="trapDialogFocus"
      >
        <div class="dialog__header">
          <h2 id="import-dialog-title">导入结果</h2>
          <button
            ref="importCloseRef"
            type="button"
            class="button button--small"
            @click="closeImportDialog"
          >
            关闭
          </button>
        </div>

        <div class="dialog__body">
          <p v-if="importDialogResults.length === 0">没有文件被导入。</p>
          <ul v-else class="import-list">
            <li
              v-for="(result, index) in importDialogResults"
              :key="`${result.name}-${index}`"
              class="import-item"
            >
              <div class="import-item__info">
                <p class="import-item__name">{{ result.name }}</p>
                <p class="import-item__detail">
                  <span
                    class="import-item__status"
                    :class="`import-item__status--${result.status}`"
                  >
                    {{ importStatusLabels[result.status] }}
                  </span>
                  <span>{{ describeImportDetail(result) }}</span>
                </p>
              </div>

              <div class="import-item__actions">
                <button
                  v-if="
                    result.status === 'imported' ||
                    result.status === 'duplicate'
                  "
                  type="button"
                  class="button button--small"
                  :disabled="!result.id || !isReady"
                  @click="handleOpenImportedEntry(result)"
                >
                  打开
                </button>
                <button
                  v-else-if="result.status === 'restore_needed'"
                  type="button"
                  class="button button--small"
                  :disabled="
                    !result.id ||
                    !isReady ||
                    restoringImportId === result.id ||
                    isImportRestored(result)
                  "
                  :aria-busy="restoringImportId === result.id"
                  @click="handleRestoreImportedEntry(result)"
                >
                  {{ isImportRestored(result) ? '已恢复' : '恢复' }}
                </button>
              </div>
            </li>
          </ul>
        </div>
      </div>
    </div>
  </div>
</template>
