<script setup lang="ts">
import DesktopTopBar from './DesktopTopBar.vue'
import KnowledgeCollections from './KnowledgeCollections.vue'
import KnowledgeAddMenu from './KnowledgeAddMenu.vue'
import MaterialViewer from './MaterialViewer.vue'
import NavIcon from './NavIcon.vue'
import ManagementPage from './ManagementPage.vue'
import ReviewReports from './ReviewReports.vue'
import RevisitWorkspace from './RevisitWorkspace.vue'
import { leaveWorkspacePage, workspacePage } from './workspacePage'
import { invoke } from '@tauri-apps/api/core'
import {
  computed,
  defineAsyncComponent,
  nextTick,
  onBeforeUnmount,
  onMounted,
  ref,
  watch,
} from 'vue'
import { createDraftStorage } from './draftStorage'
import CloudAudit from './CloudAudit.vue'
import Conversations from './Conversations.vue'
import AutomaticOrganization from './AutomaticOrganization.vue'
import DesktopExtensions from './DesktopExtensions.vue'
import FolderWatch from './FolderWatch.vue'
import BackupSchedule from './BackupSchedule.vue'
import BackupPassword from './BackupPassword.vue'
import EntryAttachments from './EntryAttachments.vue'
import EntryHistory from './EntryHistory.vue'
import FileContextMenu from './FileContextMenu.vue'
import JournalCalendar from './JournalCalendar.vue'
import JournalToKnowledge from './JournalToKnowledge.vue'
import DocumentEditorSheet from './DocumentEditorSheet.vue'
import MemoryCandidateWorkspace from './MemoryCandidateWorkspace.vue'
import MemorySources from './MemorySources.vue'
import ModelSettings from './ModelSettings.vue'
import OrganizationWorkspace from './OrganizationWorkspace.vue'
import QuestionsWorkspace from './QuestionsWorkspace.vue'
import RelationshipsWorkspace from './RelationshipsWorkspace.vue'
import SummaryWorkspace from './SummaryWorkspace.vue'
import TimelineWorkspace from './TimelineWorkspace.vue'
import WorkspaceHome from './WorkspaceHome.vue'
import MemoryReview from './MemoryReview.vue'
import MemoryEvolution from './MemoryEvolution.vue'
import type { NamedEndpoint } from './relationships'
import { useEntrySearch } from './useEntrySearch'
import {
  backupWorkspace,
  bulkEntries,
  changeOrganization,
  assignKnowledgeFolder,
  createEntry,
  createKnowledgeFolder,
  createMemory,
  encryptWorkspaceLibrary,
  entryDisplayTitle,
  entryTypeLabel,
  exportEntries,
  forgetMemory,
  foldersInTreeOrder,
  getEntry,
  getAutomaticOrganization,
  getKnowledgeOrganization,
  deleteKnowledgeFolder,
  getOrganization,
  importEntries,
  importLinkedMaterial,
  importWebPage,
  isWorkspaceError,
  listKnowledgeSources,
  materialContentUrl,
  materialTypeLabels,
  listEntries,
  lockMemory,
  memoryNatureLabels,
  memoryTypeLabels,
  pendingReviews,
  type MemoryType,
  openWorkspaceLibrary,
  privacyLabels,
  rebuildSearchIndex,
  refreshKnowledgeCopy,
  restoreEntry,
  restoreWorkspaceBackup,
  trashEntry,
  updateEntry,
  updateKnowledgeFolder,
  updateMemory,
  workspaceErrorText,
  workspaceLibraryPath,
  workspaceIsEncrypted,
  type BackupOutcome,
  type AutomaticResult,
  type CandidateResult,
  type Entry,
  type EntryAttachment,
  type EntryKind,
  type EntrySourceReference,
  type EntrySourceStatus,
  type EntrySummary,
  type EntrySearchResult,
  type EntryUpdateData,
  type EntryWriteData,
  type ExportOutcome,
  type ImportOutcome,
  type ImportMode,
  type ImportProgress,
  type ImportStatus,
  type KnowledgeSource,
  type KnowledgeOrganization,
  type KnowledgeFolder,
  type KnowledgeCopyDetails,
  type KnowledgeCopyLink,
  type MaterialDetails,
  type MemoryNature,
  type MemorySource,
  type MemorySourceRequest,
  type MemoryWriteData,
  type Organization,
  type OrganizationView,
  type PrivacyFloor,
  type PrivacyLevel,
  type SummaryResult,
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
  annotation: string
  eventDate: string
  category: string
  tagsText: string
  private: boolean
  privacyLevel: PrivacyLevel
  privacyFloor: PrivacyFloor | null
  version: number | null
  deletedAt: string | null
  createdAt: string | null
  updatedAt: string | null
  memoryType: MemoryType | ''
  nature: MemoryNature | ''
  locked: boolean
  sources: MemorySource[]
  sourceReferences: EntrySourceReference[]
  knowledgeCopy: KnowledgeCopyDetails | null
  knowledgeCopies: KnowledgeCopyLink[]
}

interface DraftSnapshot {
  kind: EntryKind
  title: string
  body: string
  annotation: string
  eventDate: string
  category: string
  tagsText: string
  private: boolean
  privacyLevel: PrivacyLevel
  memoryType: MemoryType | ''
  nature: MemoryNature | ''
  sources: MemorySourceRequest[]
}

interface RecoverableDraft {
  draft: Draft
  baseline: DraftSnapshot
}

interface Feedback {
  text: string
  tone: FeedbackTone
}

type DisplayEntry = EntrySummary & Partial<Pick<EntrySearchResult, 'snippet' | 'recall_reason'>>

interface EntryContextMenuState {
  entry: DisplayEntry
  x: number
  y: number
  returnFocus: HTMLElement | null
}

interface EntryContextMenuItem {
  id: 'open' | 'favorite' | 'unfavorite' | 'archive' | 'unarchive' | 'trash'
  label: string
  icon: string
  disabled?: boolean
  danger?: boolean
  separatorBefore?: boolean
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
  unsupported_extension: '这种格式尚不支持导入。',
  not_a_file: '没有找到该文件。',
  read_failed: '无法读取该文件。',
  file_too_large: '文件超过大小上限。文档最多 10 MiB，媒体最多 512 MiB。',
  content_too_large: '文件正文过长。',
  invalid_encoding: '文件不是有效的 UTF-8 文本。',
  original_conflict: '现有原件的字节与校验和不符。',
  original_write_failed: '无法保存原件，可重试导入。',
  transaction_failed: '无法保存条目，可重试导入。',
  invalid_document: '无法读取文档正文，请检查文件格式。',
  password_required: '请先在原应用解锁文档。',
  request_failed: '本地服务未完成此文件，可重试。',
}

const webImportErrorText: Record<string, string> = {
  invalid_url: '请输入完整的 HTTP 或 HTTPS 网址，网址中不要包含账号或密码。',
  blocked_url: '该网址未解析到公网地址。若使用代理，请检查是否启用了虚拟 IP 解析。',
  network_failed: '网页暂时无法读取，请检查地址和网络后重试。',
  redirect_failed: '网页跳转未能完成，请尝试导入最终网址。',
  unsupported_content: '此网址未返回可导入的 HTML 页面。',
  file_too_large: '网页超过 5 MiB 导入上限。',
  no_readable_content: '未能提取正文。登录后内容或依赖脚本的页面可使用剪贴板导入。',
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
const homeOpen = ref(true)
const organizationOpen = ref(false)
const organizationBusy = ref(false)
const organization = ref<Organization>({ categories: [], entries: {} })
const organizationView = ref<OrganizationView>('active')
const reviewOpen = ref(false)
const evolutionId = ref<string | null>(null)
const categoryFilter = ref('')
const activeFolder = ref('')
const knowledgeOrganization = ref<KnowledgeOrganization>({
  folders: [],
  assignments: {},
  inbox_id: '00000000-0000-4000-8000-000000000001',
})
// 文件夹树和所有下拉统一按父子顺序展示，父文件夹不能排到自己的子文件夹后面。
const orderedKnowledgeFolders = computed(() => foldersInTreeOrder(knowledgeOrganization.value.folders))
// 资料文件夹的完整路径，供资料查看器顶部显示当前位置。
const folderPaths = computed(() => {
  const byId = new Map(knowledgeOrganization.value.folders.map(folder => [folder.id, folder]))
  const paths = new Map<string, string>()
  for (const folder of knowledgeOrganization.value.folders) {
    const names: string[] = []
    let cursor: KnowledgeFolder | undefined = folder
    for (let depth = 0; cursor && depth < 32; depth += 1) {
      names.unshift(cursor.name)
      cursor = cursor.parent_id ? byId.get(cursor.parent_id) : undefined
    }
    paths.set(folder.id, names.join(' / '))
  }
  return paths
})
const currentFolderPath = computed(() => {
  const id = draft.value?.id
  if (!id || draft.value?.kind !== 'note') return ''
  const folderId = knowledgeOrganization.value.assignments[id]
  return folderId ? folderPaths.value.get(folderId) ?? '' : ''
})
// 首页“继续上次记录”取最近编辑的活动日记或资料；“写日记”在有当日草稿时改为继续写。
const resumeEntry = computed(() =>
  recentEntries.value.find(entry => entry.kind === 'journal' || entry.kind === 'note') ?? null)
const journalDraftToday = computed(() => {
  const current = draft.value
  if (!current || current.kind !== 'journal') return false
  if (!current.id) return true
  return (current.eventDate || localToday()) === localToday()
})
const memoryTypeFilter = ref<MemoryType | ''>('')
const kindFilter = ref<EntryKind | 'all'>('all')
const activeEntries = ref<EntrySummary[]>([])
const trashedEntries = ref<EntrySummary[]>([])
const listLoading = ref(false)
const listError = ref('')
const searchInput = ref<HTMLInputElement | null>(null)
const searchFiltersOpen = ref(false)
const rebuildingSearch = ref(false)
const {
  text: searchText,
  tag: searchTag,
  dateFrom: searchDateFrom,
  dateTo: searchDateTo,
  related: searchRelated,
  semantic: searchSemantic,
  hasFilters: hasSearchFilters,
  showing: showingSearch,
  entries: searchResults,
  nextOffset: searchNextOffset,
  indexing: searchIndexing,
  busy: searchBusy,
  error: searchError,
  firstPage: runSearch,
  loadMore: loadMoreSearchResults,
  resetFilters: resetSearchFilters,
} = useEntrySearch(() => view.value === 'active', () => isReady.value, kindFilter, organizationView, categoryFilter, memoryTypeFilter)

const selectedId = ref<string | null>(null)
const draft = ref<Draft | null>(null)
const baseline = ref<DraftSnapshot | null>(null)
const trashedEntry = ref<Entry | null>(null)
const editorDocumentKey = ref('')
const entryLoading = ref(false)
const editorError = ref('')
const conflictMessage = ref('')

const saving = ref(false)
const memoryBusy = ref(false)
const attachmentBusy = ref(false)
const entryAttachments = ref<InstanceType<typeof EntryAttachments> | null>(null)
const historyTarget = ref<{ id: string; version: number; kind: EntryKind } | null>(null)
const RelationGraph = defineAsyncComponent(() => import('./RelationGraph.vue'))
const graphOrigin = ref<NamedEndpoint | null>(null)
const relationshipTarget = ref<{ entry: NamedEndpoint | null; entityId?: string } | null>(null)
const timelineOpen = ref(false)
const revisitOpen = ref(false)
const journalSubView = ref<'journal' | 'revisit'>('journal')
const journalSelectedDate = ref<string | null>(localToday())
const selectedEmptyDate = ref<string | null>(null)
const revisitInitialTab = ref<'time' | 'memory' | 'relations' | 'review'>('time')
const revisitReturnFocus = ref<HTMLElement | null>(null)
const journalCalendarOpen = ref(false)
const questionsOpen = ref(false)
const conversationsOpen = ref(false)
const assistantOpen = ref(false)
const assistantScope = ref<'current' | 'journal' | 'knowledge' | 'plain'>('knowledge')
const assistantInitialQuestion = ref('')
const assistantReturnFocus = ref<HTMLElement | null>(null)
const cloudAuditOpen = ref(false)
const modelSettingsOpen = ref(false)
const autoOrganizationOpen = ref(false)
const autoOrganizationModule = ref<'knowledge' | 'journal'>('knowledge')
const extensionPage = ref<'chat_import' | 'offsite' | 'access' | null>(null)
const folderWatchOpen = ref(false)
const folderWatching = ref(false)
const knowledgeSources = ref<KnowledgeSource[]>([])
const activeKnowledgeSource = ref('')
const addMaterialOpen = ref(false)
const journalCopyOpen = ref(false)
const currentMaterial = ref<MaterialDetails | null>(null)
const materialTextVisible = ref(false)
const importingMaterial = ref(false)
const automaticPendingCount = ref<number | null>(null)
const automaticResults = ref<AutomaticResult[]>([])
const memoryPendingCount = ref<number | null>(null)
const backupScheduleOpen = ref(false)
const backupPasswordMode = ref<'create' | 'restore' | null>(null)
const summaryTarget = ref<{ entryId: string; version: number; privacyLevel: PrivacyLevel } | null>(null)
const memoryCandidateTarget = ref<{ entryId: string; version: number; privacyLevel: PrivacyLevel } | null>(null)
const trashing = ref(false)
const restoringId = ref<string | null>(null)
const importBusy = ref(false)
const exportBusy = ref(false)
const backupBusy = ref(false)
const restoreBackupBusy = ref(false)
const encryptLibraryBusy = ref(false)
const libraryActionBusy = ref(false)
const switchingMessage = ref('正在切换资料库…')
const switchingOverlay = ref<HTMLElement | null>(null)
const libraryPath = ref<string | null>(null)
const libraryPathError = ref(false)
const libraryEncrypted = ref(false)
const draftStorage = createDraftStorage<RecoverableDraft>()
const preparingRecovery = ref(true)
const draftRecoveryState = ref<'pending' | 'saved' | 'failed' | ''>('')
let recoveryLibrary: string | null = null
let recoveryMayExist = false
let recoveryWrite = 0
let recoveryTimer: ReturnType<typeof setTimeout> | undefined
const restoringImportId = ref<string | null>(null)
const restoredImportIds = ref<string[]>([])
const fileTransferBusy = computed(() =>
  importBusy.value || exportBusy.value || backupBusy.value || restoreBackupBusy.value || encryptLibraryBusy.value,
)
const libraryWriteBusy = computed(() =>
  saving.value || memoryBusy.value || attachmentBusy.value || organizationBusy.value || trashing.value || Boolean(restoringId.value) ||
  Boolean(restoringImportId.value) || rebuildingSearch.value,
)
const entryMenu = ref<EntryContextMenuState | null>(null)
const entryMenuItems = computed<EntryContextMenuItem[]>(() => {
  const current = entryMenu.value
  if (!current) return []
  const state = organization.value.entries[current.entry.id]
  const favorite = Boolean(state?.favorite)
  const archived = Boolean(state?.archived)
  const busy = !isReady.value || organizationBusy.value || libraryWriteBusy.value || fileTransferBusy.value || libraryActionBusy.value
  return [
    { id: 'open', label: '打开', icon: 'eye', disabled: busy },
    { id: favorite ? 'unfavorite' : 'favorite', label: favorite ? '取消收藏' : '收藏', icon: 'star', disabled: busy },
    { id: archived ? 'unarchive' : 'archive', label: archived ? '取消归档' : '归档', icon: 'archive', disabled: busy },
    { id: 'trash', label: '移至废纸篓…', icon: 'trash', danger: true, separatorBefore: true, disabled: busy },
  ]
})

const feedback = ref<Feedback | null>(null)
const editorSheet = ref<InstanceType<typeof DocumentEditorSheet> | null>(null)
const memorySourcesEditor = ref<InstanceType<typeof MemorySources> | null>(null)
const autofocusBody = ref(false)
let autoSaveTimer: ReturnType<typeof setTimeout> | undefined
// 与样式里的窄窗口断点保持一致：列表收为抽屉后必须能用抽屉打开。
const compactQuery = window.matchMedia('(max-width: 880px)')
const compact = ref(compactQuery.matches)
const railCollapsed = ref(false)
const railOpen = ref(false)
const railButton = ref<HTMLButtonElement | null>(null)
const homeList = ref(false)
const browsingFilters = ref(false)
const home = ref<InstanceType<typeof WorkspaceHome> | null>(null)
watch(reviewOpen, open => { if (!open) void home.value?.refreshReviews() })
const topBar = ref<InstanceType<typeof DesktopTopBar> | null>(null)
const management = ref<'settings' | 'import' | null>(null)
const reports = ref<InstanceType<typeof ReviewReports> | null>(null)
const standaloneReport = ref(false)
const navigationOpen = ref(false)
const navigationCollapsed = ref(false)
const navigationButton = ref<HTMLButtonElement | null>(null)
const sidebar = ref<HTMLElement | null>(null)
const listHidden = computed(() => navigationCollapsed.value || (homeOpen.value && !homeList.value))
const documentScroll = ref<HTMLElement | null>(null)
const editorMode = ref<'source' | 'rich' | 'preview'>('rich')
const propertiesOpen = ref(false)
const journalContextOpen = ref(false)
const dateInput = ref<HTMLInputElement | null>(null)
const trashTitle = ref<HTMLElement | null>(null)
const importDialogOpen = ref(false)
const importResults = ref<ImportOutcome[] | null>(null)
const importProgress = ref<ImportProgress | null>(null)
const webImportDialog = ref<HTMLDialogElement | null>(null)
const webImportUrl = ref('')
const webImportError = ref('')
const clipboardDialog = ref<HTMLDialogElement | null>(null)
const clipboardTitle = ref('')
const clipboardBody = ref('')
const clipboardBusy = ref(false)
const clipboardError = ref('')
const importDialogResults = computed(() => importResults.value ?? [])
const importDialogRef = ref<HTMLElement | null>(null)
const importCloseRef = ref<HTMLButtonElement | null>(null)
const confirmDialog = ref<HTMLDialogElement | null>(null)
const confirmation = ref({ title: '', text: '', action: '' })

let lastFocus: HTMLElement | null = null
let resolveConfirmation: ((accepted: boolean) => void) | undefined
let timer: ReturnType<typeof setTimeout> | undefined
let assistantCloseTimer: ReturnType<typeof setTimeout> | undefined
let disposed = false
let entryRequest = 0
let listRequest = 0
let libraryPathRequest = 0
let libraryEncryptionRequest = 0
let documentSequence = 0

const recentEntries = computed(() => activeEntries.value.filter((entry) => !organization.value.entries[entry.id]?.archived))
const knowledgeEntries = computed(() => activeEntries.value.filter(entry => entry.kind === 'note'))
// 全应用只保留一套数量口径：活动内容不含归档，归档单独计数。
// 顶栏、首页统计和模块列表都从这里取值。
const entryStats = computed(() => {
  const stats = { journal: 0, note: 0, archivedJournal: 0, archivedNote: 0 }
  for (const entry of activeEntries.value) {
    if (entry.kind !== 'journal' && entry.kind !== 'note') continue
    const archived = Boolean(organization.value.entries[entry.id]?.archived)
    if (entry.kind === 'journal') {
      if (archived) stats.archivedJournal += 1
      else stats.journal += 1
    } else if (archived) {
      stats.archivedNote += 1
    } else {
      stats.note += 1
    }
  }
  return stats
})
const activeFolderScope = computed(() => {
  if (!activeFolder.value) return null
  const ids = new Set([activeFolder.value])
  let changed = true
  while (changed) {
    changed = false
    for (const folder of knowledgeOrganization.value.folders) {
      if (folder.parent_id && ids.has(folder.parent_id) && !ids.has(folder.id)) {
        ids.add(folder.id)
        changed = true
      }
    }
  }
  return ids
})
const filteredEntries = computed<DisplayEntry[]>(() => {
  if (showingSearch.value) {
    return searchResults.value
  }
  if (view.value === 'trash') return trashedEntries.value
  return activeEntries.value.filter((entry) => {
    const state = organization.value.entries[entry.id]
    return (kindFilter.value === 'all' || entry.kind === kindFilter.value)
      && (Boolean(state?.archived) === (organizationView.value === 'archived'))
      && (organizationView.value !== 'favorite' || state?.favorite)
      && (!activeKnowledgeSource.value || entry.material?.source_id === activeKnowledgeSource.value)
      && (!activeFolderScope.value || (
        entry.kind === 'note'
        && Boolean(activeFolderScope.value.has(knowledgeOrganization.value.assignments[entry.id] ?? ''))
      ))
      && (kindFilter.value !== 'memory' || !memoryTypeFilter.value || entry.memory_type === memoryTypeFilter.value)
      && (!categoryFilter.value || entry.category === categoryFilter.value || state?.categories.includes(categoryFilter.value))
  })
})

const isMaterialEntry = computed(() =>
  Boolean(draft.value?.id && currentMaterial.value?.entry_id === draft.value.id),
)

const materialText = computed(() => draft.value?.body?.trim() ?? '')

const trashedGroups = computed(() => [
  {
    id: 'journal',
    label: '日记',
    entries: trashedEntries.value.filter(entry => entry.kind === 'journal' || entry.kind === 'memory'),
  },
  {
    id: 'knowledge',
    label: '知识库',
    entries: trashedEntries.value.filter(entry => entry.kind === 'note'),
  },
].filter(group => group.entries.length > 0))
function formatJournalGroupLabel(dateStr: string): string {
  const today = localToday()
  if (dateStr === today) {
    const [, m, d] = dateStr.split('-').map(Number)
    return `今天 · ${m}月${d}日`
  }
  const [ty, tm, td] = today.split('-').map(Number)
  const yesterdayDate = new Date(ty, tm - 1, td - 1)
  const yesterday = `${yesterdayDate.getFullYear()}-${String(yesterdayDate.getMonth() + 1).padStart(2, '0')}-${String(yesterdayDate.getDate()).padStart(2, '0')}`
  if (dateStr === yesterday) {
    const [, m, d] = dateStr.split('-').map(Number)
    return `昨天 · ${m}月${d}日`
  }
  const match = /^(\d{4})-(\d{2})-(\d{2})$/.exec(dateStr)
  if (!match) return dateStr
  const [, y, m, d] = match
  const parsed = new Date(Number(y), Number(m) - 1, Number(d))
  const weekday = new Intl.DateTimeFormat('zh-CN', { weekday: 'short' }).format(parsed)
  return Number(y) === ty
    ? `${Number(m)}月${Number(d)}日 ${weekday}`
    : `${y}年${Number(m)}月${Number(d)}日`
}

function entryDateKey(entry: DisplayEntry): string {
  if (entry.event_date) return entry.event_date
  const date = new Date(entry.created_at)
  if (Number.isNaN(date.getTime())) return ''
  return `${date.getFullYear()}-${String(date.getMonth() + 1).padStart(2, '0')}-${String(date.getDate()).padStart(2, '0')}`
}

const entryListGroups = computed<Array<{ id: string; label: string; entries: DisplayEntry[] }>>(() => {
  if (view.value === 'trash') return trashedGroups.value
  if (view.value === 'active' && activePage.value === 'journal' && !showingSearch.value) {
    if (journalSelectedDate.value) {
      const targetDate = journalSelectedDate.value
      const dayEntries = filteredEntries.value.filter(entry => entryDateKey(entry) === targetDate)
      return [{
        id: targetDate,
        label: formatJournalGroupLabel(targetDate),
        entries: dayEntries,
      }]
    }
    const map = new Map<string, DisplayEntry[]>()
    for (const entry of filteredEntries.value) {
      const key = entryDateKey(entry) || 'undated'
      const list = map.get(key)
      if (list) list.push(entry)
      else map.set(key, [entry])
    }
    return [...map.entries()]
      .sort(([a], [b]) => b.localeCompare(a))
      .map(([dateKey, entries]) => ({
        id: dateKey,
        label: dateKey === 'undated' ? '未标注日期' : formatJournalGroupLabel(dateKey),
        entries,
      }))
  }
  return [{ id: 'all', label: '', entries: filteredEntries.value }]
})

const recallReasonLabels: Record<string, string> = {
  direct: '直接命中',
  relation: '关联资料',
  entity: '实体关联',
  source: '记忆来源',
  semantic: '语义相近',
}

const journalRelatedEntries = computed(() => {
  const current = draft.value
  if (!current || activePage.value !== 'journal') return []
  const tags = new Set(parseTags(current.tagsText))
  return activeEntries.value
    .filter(entry => entry.id !== current.id && entry.kind === 'journal')
    .map(entry => ({
      entry,
      score: entry.tags.filter(tag => tags.has(tag)).length,
    }))
    .filter(item => item.score > 0)
    .sort((left, right) => right.score - left.score
      || new Date(right.entry.updated_at).getTime() - new Date(left.entry.updated_at).getTime())
    .slice(0, 4)
    .map(item => item.entry)
})

const journalContextCount = computed(() => {
  if (!draft.value || activePage.value !== 'journal') return 0
  return journalRelatedEntries.value.length + draft.value.knowledgeCopies.length + ((memoryPendingCount.value ?? 0) > 0 ? 1 : 0)
})

const knowledgeEmpty = computed(() =>
  !homeOpen.value
  && view.value === 'active'
  && activePage.value === 'knowledge'
  && !knowledgeEntries.value.length
  && !showingSearch.value
  && !activeKnowledgeSource.value,
)
const assistantContextTitle = computed(() => {
  const current = draft.value
  if (!current) return ''
  return current.title.trim() || current.body.trim().slice(0, 80)
})

const currentEntrySummary = computed<EntrySummary | null>(() => {
  const current = draft.value
  if (current?.id) {
    return activeEntries.value.find(entry => entry.id === current.id) ?? {
      id: current.id,
      kind: current.kind,
      title: current.title,
      event_date: current.eventDate || null,
      category: current.category || null,
      tags: parseTags(current.tagsText),
      private: current.private,
      created_at: current.createdAt ?? '',
      updated_at: current.updatedAt ?? '',
      deleted_at: current.deletedAt,
      version: current.version ?? 0,
      ...(currentMaterial.value ? { material: currentMaterial.value } : {}),
      ...(current.kind === 'memory' ? { memory_type: current.memoryType || null } : {}),
    }
  }
  return selectedId.value
    ? activeEntries.value.find(entry => entry.id === selectedId.value) ?? null
    : null
})

const currentOrganizationResult = computed(() => {
  const id = draft.value?.id
  if (!id) return null
  return automaticResults.value.find(record =>
    record.entry_id === id && record.status === 'ready' && record.result,
  ) ?? null
})

const hasConflict = computed(() => conflictMessage.value !== '')

const libraryName = computed(() => {
  const path = libraryPath.value
  if (!path) {
    return ''
  }
  const trimmed = path.replace(/[\\/]+$/, '')
  const index = Math.max(trimmed.lastIndexOf('\\'), trimmed.lastIndexOf('/'))
  return trimmed.slice(index + 1) || trimmed
})

const isDirty = computed(() => {
  if (!draft.value) {
    return false
  }
  if (!baseline.value) {
    return true
  }
  return !snapshotsEqual(snapshotDraft(draft.value), baseline.value)
})

const saveStateTone = computed<'idle' | 'saving' | 'dirty' | 'saved' | 'conflict'>(() => {
  if (!draft.value) return 'idle'
  if (hasConflict.value) return 'conflict'
  if (saving.value) return 'saving'
  if (isDirty.value) return 'dirty'
  return draft.value.id && !isMaterialEntry.value ? 'saved' : 'idle'
})

const saveStateText = computed(() => {
  if (!draft.value) {
    return ''
  }
  if (hasConflict.value) {
    return '版本冲突'
  }
  if (saving.value) {
    return '保存中…'
  }
  if (isDirty.value) {
    if (draft.value.kind !== 'memory' && draftRecoveryState.value === 'failed') {
      return '草稿保存失败'
    }
    return '未保存'
  }
  return draft.value.id && !isMaterialEntry.value ? '已保存' : ''
})

const isTodayBlankJournal = computed(() => {
  const current = draft.value
  return Boolean(
    current
    && current.kind === 'journal'
    && current.id === null
    && current.eventDate === localToday()
    && !current.title.trim()
    && !current.body.trim(),
  )
})

const recentJournalsForBlank = computed(() => {
  const today = localToday()
  return activeEntries.value
    .filter(entry => entry.kind === 'journal' && entry.event_date !== today)
    .sort((left, right) =>
      (right.event_date || right.updated_at).localeCompare(left.event_date || left.updated_at),
    )
    .slice(0, 4)
})

const canSave = computed(
  () =>
    Boolean(draft.value) &&
    isReady.value &&
    !saving.value &&
    !memoryBusy.value &&
    !hasConflict.value &&
    Boolean(
      draft.value?.kind === 'journal'
        ? draft.value.title.trim() || draft.value.body.trim()
        : draft.value?.title.trim(),
    ),
)

const canTrash = computed(
  () =>
    Boolean(draft.value?.id) &&
    draft.value?.version !== null &&
    isReady.value &&
    !saving.value &&
    !memoryBusy.value &&
    !trashing.value &&
    !attachmentBusy.value &&
    !hasConflict.value,
)

const canRestoreSelected = computed(
  () =>
    Boolean(trashedEntry.value) &&
    isReady.value &&
    !saving.value &&
    !restoringId.value,
)

const canMergeMemory = computed(() =>
  Boolean(
    draft.value &&
    draft.value.kind === 'memory' &&
    draft.value.id &&
    draft.value.id === evolutionId.value &&
    draft.value.version !== null &&
    isReady.value &&
    !saving.value &&
    !memoryBusy.value &&
    !hasConflict.value &&
    !isDirty.value &&
    !libraryWriteBusy.value &&
    !fileTransferBusy.value &&
    !libraryActionBusy.value,
  ),
)

function workflowUnavailableReason(label: string): string {
  const current = draft.value
  if (!current || current.kind === 'memory') {
    return `仅已保存的笔记或日记可以使用${label}。`
  }
  if (!isReady.value) {
    return '本地服务尚未就绪。'
  }
  if (current.id === null || current.version === null) {
    return `请先保存条目，再使用${label}。`
  }
  if (hasConflict.value) {
    return `请先重新加载服务器版本，再使用${label}。`
  }
  if (libraryWriteBusy.value || fileTransferBusy.value || libraryActionBusy.value) {
    return '有正在进行的写入或文件操作，请稍后再试。'
  }
  if (isDirty.value) {
    return `请先保存当前修改，再使用${label}。`
  }
  return ''
}

const summaryUnavailableReason = computed(() => workflowUnavailableReason('摘要'))

const memoryCandidateUnavailableReason = computed(() =>
  workflowUnavailableReason('记忆候选') || (draft.value?.privacyLevel === 'local_only' ? '高度私密条目仅允许本机处理。' : ''),
)

const fileCommands = computed(() => [
  { id: 'save', label: '保存', shortcut: 'Ctrl+S', disabled: !canSave.value },
  { id: 'import', label: '导入文件…', disabled: !isReady.value || fileTransferBusy.value, separatorBefore: true },
  { id: 'chat_import', label: '导入聊天记录…', disabled: !isReady.value || fileTransferBusy.value },
  { id: 'folder-watch', label: folderWatching.value ? '资料源监控中…' : '关联资料目录…', disabled: !isReady.value || fileTransferBusy.value },
  { id: 'import-folder', label: '导入文件夹…', disabled: !isReady.value || fileTransferBusy.value },
  { id: 'import-web', label: '导入网址…', disabled: !isReady.value || fileTransferBusy.value || libraryWriteBusy.value },
  { id: 'import-clipboard', label: '导入剪贴板…', disabled: !isReady.value || fileTransferBusy.value },
  { id: 'export', label: libraryEncrypted.value ? '导出资料库（明文）…' : '导出资料库…', disabled: !isReady.value || fileTransferBusy.value },
  { id: 'backup', label: libraryEncrypted.value ? '完整备份（明文 ZIP）…' : '完整备份…', disabled: !isReady.value || fileTransferBusy.value },
  { id: 'offsite', label: '异地加密备份…', disabled: !isReady.value || fileTransferBusy.value },
  { id: 'encrypted-backup', label: '加密备份…', disabled: !isReady.value || fileTransferBusy.value },
  { id: 'backup-schedule', label: '自动备份…', disabled: !isReady.value || fileTransferBusy.value || libraryEncrypted.value },
  { id: 'restore-backup', label: '从备份恢复…', disabled: !isReady.value || fileTransferBusy.value },
  { id: 'restore-encrypted-backup', label: '从加密备份恢复…', disabled: !isReady.value || fileTransferBusy.value },
  { id: 'cloud-audit', label: '云端发送记录…', disabled: !isReady.value, separatorBefore: true },
  { id: 'access', label: '开放接口…', disabled: !isReady.value },
  { id: 'model-settings', label: '模型设置…', disabled: !isReady.value },
  { id: 'auto-organization', label: '自动整理…', disabled: !isReady.value },
  {
    id: 'encrypt-library',
    label: '创建加密资料库副本…',
    disabled: !isReady.value || fileTransferBusy.value || libraryWriteBusy.value || libraryActionBusy.value || libraryEncrypted.value,
    separatorBefore: true,
  },
  { id: 'open-library', label: '打开资料库…', disabled: libraryActionBusy.value || fileTransferBusy.value || libraryWriteBusy.value, separatorBefore: true },
  { id: 'rebuild-search', label: '重建检索索引', disabled: !isReady.value || rebuildingSearch.value, separatorBefore: true },
])

const entryKindLabels: Record<EntryKind, string> = { note: '笔记', journal: '日记', memory: '记忆' }
const sourceStatusLabels: Record<EntrySourceStatus, string> = {
  current: '保存时版本',
  changed: '原文已更新',
  unavailable: '来源不可用',
  forgotten: '片段已遗忘',
  legacy: '旧版关联',
}

function sourceCanOpen(source: EntrySourceReference): boolean {
  return source.status !== 'unavailable' && source.status !== 'forgotten'
}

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
    if (!disposed && !libraryActionBusy.value && isBackendStatus(next)) {
      status.value = next
    }
  } catch {
    if (!disposed && !libraryActionBusy.value) {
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

let feedbackTimer: number | undefined
// 底部提示是临时反馈，不应在切换页面后一直留在状态栏里。
watch(feedback, value => {
  if (feedbackTimer !== undefined) {
    window.clearTimeout(feedbackTimer)
    feedbackTimer = undefined
  }
  if (!value?.text) return
  feedbackTimer = window.setTimeout(() => {
    feedback.value = null
    feedbackTimer = undefined
  }, value.tone === 'error' ? 9000 : 5000)
})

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

const privacyRank: Record<PrivacyLevel, number> = {
  normal: 0,
  private: 1,
  local_only: 2,
}

function atLeastPrivacy(level: PrivacyLevel, floor: PrivacyFloor | null | undefined): PrivacyLevel {
  return floor && privacyRank[level] < privacyRank[floor] ? floor : level
}

const privacyFloorLabel = computed(() =>
  draft.value?.privacyFloor ? privacyLabels[draft.value.privacyFloor] : '',
)

const privacyOptions = computed(() => {
  const floor = draft.value?.privacyFloor
  return (Object.keys(privacyLabels) as PrivacyLevel[]).map((level) => ({
    level,
    label: privacyLabels[level],
    disabled: Boolean(floor && privacyRank[level] < privacyRank[floor]),
  }))
})

function emptyDraft(kind: EntryKind): Draft {
  return {
    id: null,
    kind,
    title: '',
    body: '',
    annotation: '',
    eventDate: kind === 'journal' ? localToday() : '',
    category: '',
    tagsText: '',
    private: false,
    privacyLevel: 'normal',
    privacyFloor: null,
    version: null,
    deletedAt: null,
    createdAt: null,
    updatedAt: null,
    memoryType: '',
    nature: '',
    locked: false,
    sources: [],
    sourceReferences: [],
    knowledgeCopy: null,
    knowledgeCopies: [],
  }
}

function draftFromEntry(entry: Entry): Draft {
  const privacyFloor = entry.privacy_floor ?? null
  const privacyLevel = atLeastPrivacy(
    entry.privacy_level ?? (entry.private ? 'local_only' : 'normal'),
    privacyFloor,
  )
  return {
    id: entry.id,
    kind: entry.kind,
    title: entry.title,
    body: entry.body,
    annotation: entry.annotation ?? '',
    eventDate: entry.event_date ?? '',
    category: entry.category ?? '',
    tagsText: entry.tags.join('，'),
    private: entry.private || privacyLevel !== 'normal',
    privacyLevel,
    privacyFloor,
    version: entry.version,
    deletedAt: entry.deleted_at,
    createdAt: entry.created_at,
    updatedAt: entry.updated_at,
    memoryType: entry.memory?.memory_type ?? '',
    nature: entry.memory?.nature ?? '',
    locked: entry.memory?.locked ?? false,
    sources: entry.memory?.sources ?? [],
    sourceReferences: entry.source_references ?? [],
    knowledgeCopy: entry.knowledge_copy ?? null,
    knowledgeCopies: entry.knowledge_copies ?? [],
  }
}

function snapshotDraft(current: Draft): DraftSnapshot {
  return {
    kind: current.kind,
    title: current.title,
    body: current.body,
    annotation: current.annotation,
    eventDate: current.eventDate,
    category: current.category,
    tagsText: current.tagsText,
    private: current.private,
    privacyLevel: current.privacyLevel ?? (current.private ? 'local_only' : 'normal'),
    memoryType: current.memoryType,
    nature: current.nature,
    sources: current.sources.map(({ entry_id, version, start, end }) => ({ entry_id, version, start, end })),
  }
}

function snapshotsEqual(left: DraftSnapshot, right: DraftSnapshot): boolean {
  return (
    left.kind === right.kind &&
    left.title === right.title &&
    left.body === right.body &&
    left.annotation === right.annotation &&
    left.eventDate === right.eventDate &&
    left.category === right.category &&
    left.tagsText === right.tagsText &&
    left.private === right.private &&
    left.privacyLevel === (right.privacyLevel ?? (right.private ? 'local_only' : 'normal')) &&
    left.memoryType === right.memoryType &&
    left.nature === right.nature &&
    left.sources.length === right.sources.length &&
    left.sources.every((source, index) => {
      const other = right.sources[index]
      return source.entry_id === other.entry_id && source.version === other.version &&
        source.start === other.start && source.end === other.end
    })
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
    annotation: current.annotation.trim(),
    event_date: current.eventDate || null,
    category: current.category.trim() || null,
    tags: parseTags(current.tagsText),
    private: current.private,
    ...(current.kind === 'memory' ? {} : { privacy_level: current.privacyLevel }),
  }
}

function describeError(error: unknown): string {
  const text = workspaceErrorText(error).trim()
  const memoryErrors: Record<string, string> = {
    SOURCE_CHANGED: '原文已更新，请重新核对后保存。',
    SOURCE_UNAVAILABLE: '来源已不可用，请检查来源列表。',
    SOURCE_RANGE_INVALID: '原文片段范围无效，请重新选取。',
    SOURCE_DUPLICATE: '同一条原文只能关联一次。',
    MEMORY_EDITOR_REQUIRED: '请通过记忆编辑入口保存。',
    DERIVED_PRIVACY_REQUIRED: '该笔记由问答或对话派生并关联来源，隐私等级不能低于来源要求。请选择更高等级后再保存。',
  }
  if (memoryErrors[text]) return memoryErrors[text]
  if (!text) {
    return '请稍后重试。'
  }
  if (text.includes('VERSION_CONFLICT')) {
    return '条目已在别处更新。'
  }
  if (text.includes('DERIVED_PRIVACY_REQUIRED')) {
    return memoryErrors.DERIVED_PRIVACY_REQUIRED
  }
  if (text.includes('PRIVATE_CONFIRMATION_REQUIRED')) {
    return '需要确认是否导出私密内容。'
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
  const counts = [`${result.entries} 条条目`, `${result.originals} 个原件`]
  if (result.entities || result.relations) {
    counts.push(`${result.entities} 个实体`, `${result.relations} 条关系`)
  }
  return `已导出 ${counts.join('、')}${suffix}`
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
  if (isDirty.value && !hasConflict.value && canAutoSaveDraft(current)) {
    cancelAutoSave()
    await saveDraft({ silent: true })
    if (!isDirty.value && !hasConflict.value) {
      return true
    }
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
  currentMaterial.value = null
  journalCopyOpen.value = false
  materialTextVisible.value = false
  conflictMessage.value = ''
  editorError.value = ''
  editorDocumentKey.value = ''
  propertiesOpen.value = false
  homeOpen.value = false
}

const pageLabels: Record<string, string> = {
  organize: '批量整理',
  home: '首页', journal: '日记', note: '知识库', knowledge: '知识库', memory: '记忆', graph: '关系图谱',
  timeline: '时间线', assistant: 'AI 助手', reports: 'AI 回顾', import: '导入资料',
  auto: '自动整理', trash: '回收站', settings: '设置',
}
const activePage = computed(() => {
  if (workspacePage.value?.id) return workspacePage.value.id
  if (management.value) return management.value
  if (view.value === 'trash') return 'trash'
  if (homeOpen.value) return 'home'
  if (kindFilter.value === 'journal' || kindFilter.value === 'memory') return 'journal'
  return 'knowledge'
})
const navDisabled = computed(() => {
  const ids = !isReady.value ? ['graph','timeline','assistant','reports','auto','import'] : []
  if (fileTransferBusy.value || libraryWriteBusy.value) ids.push('assistant')
  if (saving.value || memoryBusy.value || preparingRecovery.value) ids.push('home','journal','note','memory','trash')
  return ids
})
const tools = computed(() => [
  { id: 'calendar', label: '日记日历', disabled: !isReady.value || listLoading.value || !!listError.value },
  { id: 'organize', label: '批量整理', disabled: !isReady.value || listLoading.value || !!listError.value || libraryWriteBusy.value },
  { id: 'entities', label: '实体管理', disabled: !isReady.value },
  { id: 'review', label: '待审核记忆', disabled: !isReady.value },
  { id: 'questions', label: '资料库问答', disabled: navDisabled.value.includes('assistant') },
])

const quickEntryCommands = computed(() => [
  { id: 'journal', label: '写日记', disabled: !isReady.value || saving.value || memoryBusy.value },
  { id: 'note', label: '新建笔记', disabled: !isReady.value || saving.value || memoryBusy.value },
  { id: 'import', label: '添加资料', disabled: !isReady.value || fileTransferBusy.value },
])

function toggleRail() {
  if (!compact.value) {
    railCollapsed.value = !railCollapsed.value
    return
  }
  navigationOpen.value = false
  railOpen.value = !railOpen.value
  void nextTick(() => {
    if (railOpen.value) document.querySelector<HTMLButtonElement>('#primary-nav button:not(:disabled)')?.focus()
    else railButton.value?.focus()
  })
}

async function navigate(id: string) {
  if (railOpen.value) toggleRail()
  if (workspacePage.value?.id === id || !(await leaveWorkspacePage())) return
  topBar.value?.clearSearch()
  if (assistantOpen.value) closeAssistant()
  if (id === 'memory-library') id = 'memory'
  if (id === 'knowledge') id = 'note'
  management.value = null
  navigationOpen.value = false
  if (id === 'import') {
    openAddMaterial()
    return
  }
  if (id === 'settings') {
    management.value = id
    return
  }
  if (id === 'journal' || id === 'note' || id === 'memory') {
    if (view.value === 'trash') await switchView('active')
    if (view.value !== 'active') return
    if (draft.value && draft.value.kind !== id) {
      if (!(await confirmDiscardIfNeeded('切换工作区'))) return
      clearEditor()
    }
    homeOpen.value = false
    selectedEmptyDate.value = null
    journalSubView.value = 'journal'
    browsingFilters.value = false
    kindFilter.value = id
    organizationView.value = 'active'
    categoryFilter.value = ''
    activeFolder.value = ''
    memoryTypeFilter.value = ''
    if (id !== 'note') activeKnowledgeSource.value = ''
    searchText.value = ''
    resetSearchFilters()
    searchFiltersOpen.value = false
    navigationCollapsed.value = false
    await nextTick()
    if (id === 'journal') {
      const today = localToday()
      journalSelectedDate.value = today
      if (!draft.value) {
        const todayJournal = filteredEntries.value.find(
          entry => entry.kind === 'journal' && entry.event_date === today,
        )
        if (todayJournal) {
          await selectEntry(todayJournal)
        } else {
          startNewDraft('journal', today, { focusBody: true })
        }
      }
    } else if (!draft.value && filteredEntries.value[0]) {
      await selectEntry(filteredEntries.value[0])
    }
    if (compact.value) toggleNavigation()
    return
  }
  switch (id) {
    case 'home':
      if (view.value === 'trash') await switchView('active')
      if (view.value === 'active') await openHome()
      break
    case 'trash':
      await switchView('trash')
      navigationCollapsed.value = false
      if (compact.value && view.value === 'trash') toggleNavigation()
      break
    case 'graph': {
      const item = activeEntries.value.find(entry => entry.id === selectedId.value) ?? recentEntries.value[0]
      if (item) graphOrigin.value = { kind: 'entry', id: item.id, label: item.title, item_kind: item.kind }
      else relationshipTarget.value = { entry: null }
      break
    }
    case 'entities': relationshipTarget.value = { entry: null }; break
    case 'calendar': journalCalendarOpen.value = true; break
    case 'organize': await openOrganization(); break
    case 'review': reviewOpen.value = true; break
    case 'questions': openQuestionsWorkspace(); break
    case 'timeline': openTimelineWorkspace(); break
    case 'chat':
    case 'assistant': openConversationsWorkspace(); break
    case 'auto': autoOrganizationOpen.value = true; break
    case 'reports':
      if (!reports.value) {
        standaloneReport.value = true
        await nextTick()
      }
      reports.value?.openReview()
      break
  }
}

async function newFromBar(id: string) {
  if (!(await leaveWorkspacePage())) return
  railOpen.value = false
  management.value = null
  runNewCommand(id)
}

async function topQuick(id: string) {
  if (id === 'import') {
    if (!isReady.value || fileTransferBusy.value) return
    addMaterialOpen.value = true
    return
  }
  await newFromBar(id)
}

function openAddMaterial(): void {
  if (!isReady.value || fileTransferBusy.value) return
  addMaterialOpen.value = true
}

function addMaterialAction(action: 'files' | 'folder' | 'watch' | 'web' | 'clipboard' | 'chat'): void {
  switch (action) {
    case 'files': void handleImport('files'); break
    case 'folder': void handleImport('folder'); break
    case 'watch': folderWatchOpen.value = true; break
    case 'web': openWebImport(); break
    case 'clipboard': void openClipboardImport(); break
    case 'chat': extensionPage.value = 'chat_import'; break
  }
}

async function importMaterialCopy(): Promise<void> {
  const material = currentMaterial.value
  if (!material || material.storage !== 'linked' || importingMaterial.value) return
  importingMaterial.value = true
  try {
    currentMaterial.value = await importLinkedMaterial(material.entry_id)
    materialTextVisible.value = false
    await refreshLists()
    setFeedback('已将这份外部资料收进资料库。', 'success')
  } catch (error) {
    if (isWorkspaceError(error, 'MATERIAL_ALREADY_MANAGED')) {
      setFeedback('相同原件已经收进资料库。', 'info')
      await refreshLists()
    } else {
      setFeedback(`未能收进资料库：${describeError(error)}`, 'error')
    }
  } finally {
    importingMaterial.value = false
  }
}

function openAutomaticOrganization(): void {
  if (!isReady.value || fileTransferBusy.value) return
  if (assistantOpen.value) closeAssistant()
  autoOrganizationModule.value = activePage.value === 'journal' ? 'journal' : 'knowledge'
  autoOrganizationOpen.value = true
}

function filterKnowledgeByTag(tag: string) {
  searchText.value = ''
  searchTag.value = tag
  resetSearchFilters()
  searchTag.value = tag
  browsingFilters.value = true
  homeList.value = true
  void runSearch()
}

async function openAssistant(
  scope: 'current' | 'journal' | 'knowledge' | 'plain' = 'knowledge',
  initialQuestion = '',
) {
  if (!isReady.value || fileTransferBusy.value || libraryWriteBusy.value) return
  if (!(await leaveWorkspacePage())) return
  management.value = null
  questionsOpen.value = false
  conversationsOpen.value = false
  assistantScope.value = scope === 'current' && !assistantContextTitle.value ? 'knowledge' : scope
  assistantInitialQuestion.value = initialQuestion
  assistantReturnFocus.value = document.activeElement instanceof HTMLElement ? document.activeElement : null
  assistantOpen.value = true
}

function closeAssistant() {
  if (!assistantOpen.value) return
  const target = assistantReturnFocus.value
  const dock = document.querySelector<HTMLDialogElement>('.conversations-dialog--dock[open]')
  if (dock && !dock.classList.contains('is-closing')) {
    dock.classList.add('is-closing')
    window.clearTimeout(assistantCloseTimer)
    assistantCloseTimer = window.setTimeout(() => finishAssistantClose(target), 170)
    return
  }
  finishAssistantClose(target)
}

function finishAssistantClose(target: HTMLElement | null) {
  assistantOpen.value = false
  assistantInitialQuestion.value = ''
  assistantReturnFocus.value = null
  window.clearTimeout(assistantCloseTimer)
  assistantCloseTimer = undefined
  void nextTick(() => {
    if (target?.isConnected) target.focus()
  })
}

async function openRevisit(
  viewName: 'time' | 'memory' | 'relations' | 'review',
  event?: MouseEvent,
) {
  if (!isReady.value) return
  const trigger = event?.currentTarget instanceof HTMLElement
    ? event.currentTarget
    : document.activeElement instanceof HTMLElement
      ? document.activeElement
      : null
  if (!(await leaveWorkspacePage())) return
  if (view.value === 'trash') await switchView('active')
  revisitReturnFocus.value = trigger
  revisitInitialTab.value = viewName
  homeOpen.value = false
  kindFilter.value = 'journal'
  journalSubView.value = 'revisit'
  revisitOpen.value = false
}

function closeRevisit() {
  revisitOpen.value = false
  journalSubView.value = 'journal'
  if (!draft.value && !selectedEmptyDate.value && activePage.value === 'journal') {
    const today = localToday()
    const todayJournal = filteredEntries.value.find(
      entry => entry.kind === 'journal' && entry.event_date === today,
    )
    if (todayJournal) void selectEntry(todayJournal)
    else startNewDraft('journal', today, { focusBody: true })
  }
  const target = revisitReturnFocus.value
  revisitReturnFocus.value = null
  void nextTick(() => {
    target?.isConnected && target.focus()
  })
}

async function openEntryFromRevisit(id: string) {
  revisitOpen.value = false
  journalSubView.value = 'journal'
  await nextTick()
  await openRelatedEntry(id)
}

async function openTimelineFromRevisit() {
  revisitOpen.value = false
  await nextTick()
  openTimelineWorkspace()
}

async function openGraphFromRevisit() {
  revisitOpen.value = false
  await nextTick()
  await navigate('graph')
}

async function openReportsFromRevisit() {
  revisitOpen.value = false
  await nextTick()
  await navigate('reports')
}

async function openMemoryReviewFromRevisit() {
  revisitOpen.value = false
  await nextTick()
  reviewOpen.value = true
}

async function newMemoryFromRevisit() {
  revisitOpen.value = false
  await nextTick()
  await requestNewEntry('memory')
}

async function searchFromBar(query = '') {
  if (!(await leaveWorkspacePage())) return
  management.value = null
  railOpen.value = false
  homeList.value = true
  browsingFilters.value = true
  kindFilter.value = 'all'
  searchText.value = query
  await focusSearch()
}

async function searchAllFromBar(query: string) {
  await searchFromBar(query)
}

async function askFromBar(query: string) {
  await openAssistant(assistantContextTitle.value ? 'current' : 'knowledge', query)
}

async function openGlobalSearchEntry(entry: EntrySearchResult) {
  if (!(await leaveWorkspacePage())) return
  if (view.value !== 'active') await switchView('active')
  management.value = null
  railOpen.value = false
  await selectEntry(entry)
}

async function openHome(): Promise<void> {
  homeList.value = false
  browsingFilters.value = false
  if (homeOpen.value) {
    if (compact.value) closeNavigation()
    return
  }
  if (saving.value || memoryBusy.value) return
  homeOpen.value = true
  navigationOpen.value = false
}

async function openOrganization(): Promise<void> {
  if (!isReady.value || libraryWriteBusy.value || fileTransferBusy.value) return
  if (activePage.value !== 'knowledge') {
    setFeedback('资料文件夹和批量整理只作用于知识库。', 'error')
    return
  }
  if (!(await confirmDiscardIfNeeded('整理资料'))) return
  if (isDirty.value || hasConflict.value) clearEditor()
  organizationOpen.value = true
}

async function applyOrganization(next: Organization): Promise<void> {
  organization.value = next
  await refreshLists()
  const current = draft.value
  const saved = current?.id && activeEntries.value.find((entry) => entry.id === current.id)
  if (saved && current && saved.version !== current.version && !isDirty.value) {
    await openActiveEntry(saved.id)
  }
}

async function createFolder(name: string, parentId: string | null): Promise<void> {
  if (!isReady.value || organizationBusy.value) return
  organizationBusy.value = true
  feedback.value = null
  try {
    const next = await createKnowledgeFolder(name, parentId)
    knowledgeOrganization.value = next
    const created = [...next.folders]
      .filter(folder => folder.name === name.trim() && folder.parent_id === parentId)
      .sort((left, right) => right.created_at.localeCompare(left.created_at))[0]
    if (created) activeFolder.value = created.id
    feedback.value = { text: `已创建资料文件夹「${name.trim()}」。`, tone: 'success' }
  } catch {
    feedback.value = { text: '资料文件夹创建失败，请检查名称或父文件夹。', tone: 'error' }
  } finally {
    organizationBusy.value = false
  }
}

async function renameFolder(folderId: string, name: string): Promise<void> {
  if (!isReady.value || organizationBusy.value) return
  organizationBusy.value = true
  try {
    knowledgeOrganization.value = await updateKnowledgeFolder(folderId, { name })
    feedback.value = { text: `资料文件夹已重命名为「${name.trim()}」。`, tone: 'success' }
  } catch (cause) {
    feedback.value = {
      text: isWorkspaceError(cause, 'KNOWLEDGE_FOLDER_EXISTS')
        ? '同一层级已有同名资料文件夹。'
        : '资料文件夹重命名失败。',
      tone: 'error',
    }
  } finally {
    organizationBusy.value = false
  }
}

async function moveFolder(folderId: string, parentId: string | null): Promise<void> {
  if (!isReady.value || organizationBusy.value) return
  organizationBusy.value = true
  try {
    knowledgeOrganization.value = await updateKnowledgeFolder(folderId, { parent_id: parentId })
    feedback.value = { text: '资料文件夹位置已更新。', tone: 'success' }
  } catch (cause) {
    feedback.value = {
      text: isWorkspaceError(cause, 'KNOWLEDGE_FOLDER_CYCLE')
        ? '不能把资料文件夹移动到自身或其子文件夹中。'
        : '资料文件夹移动失败。',
      tone: 'error',
    }
  } finally {
    organizationBusy.value = false
  }
}

async function deleteFolder(folderId: string, name: string): Promise<void> {
  if (!isReady.value || organizationBusy.value) return
  if (!(await askConfirmation(
    '删除资料文件夹',
    `仅空文件夹可以删除。确认删除「${name}」？其中的资料和子文件夹不会被静默删除。`,
    '删除空文件夹',
  ))) return
  organizationBusy.value = true
  try {
    knowledgeOrganization.value = await deleteKnowledgeFolder(folderId)
    if (activeFolder.value === folderId) activeFolder.value = ''
    feedback.value = { text: `已删除空资料文件夹「${name}」。`, tone: 'success' }
  } catch (cause) {
    feedback.value = {
      text: isWorkspaceError(cause, 'KNOWLEDGE_FOLDER_NOT_EMPTY')
        ? '该资料文件夹仍包含资料或子文件夹，请先移动或处理其中的内容。'
        : isWorkspaceError(cause, 'KNOWLEDGE_FOLDER_SYSTEM')
          ? '收集箱是系统文件夹，不能删除。'
          : '资料文件夹删除失败。',
      tone: 'error',
    }
  } finally {
    organizationBusy.value = false
  }
}

async function moveCurrentToFolder(event: Event): Promise<void> {
  const current = draft.value
  const folderId = (event.target as HTMLSelectElement).value
  if (!current?.id || current.kind !== 'note' || !folderId || organizationBusy.value) return
  organizationBusy.value = true
  try {
    knowledgeOrganization.value = await assignKnowledgeFolder(folderId, [current.id])
    feedback.value = { text: '已移动资料文件夹；标签和正文未改变。', tone: 'success' }
  } catch {
    feedback.value = { text: '移动资料失败，请刷新后重试。', tone: 'error' }
  } finally {
    organizationBusy.value = false
  }
}

async function journalCopied(entry: Entry): Promise<void> {
  journalCopyOpen.value = false
  feedback.value = { text: `已收进知识库：「${entry.title}」。`, tone: 'success' }
  view.value = 'active'
  homeOpen.value = false
  kindFilter.value = 'note'
  organizationView.value = 'active'
  activeFolder.value = ''
  activeKnowledgeSource.value = ''
  categoryFilter.value = ''
  memoryTypeFilter.value = ''
  await refreshLists()
  await openActiveEntry(entry.id)
}

async function refreshCurrentKnowledgeCopy(): Promise<void> {
  const current = draft.value
  if (!current?.id || !current.version || current.kind !== 'note' || !current.knowledgeCopy) return
  if (!(await askConfirmation(
    '更新知识副本',
    '这会用来源日记的最新正文覆盖当前副本正文，并合并新增附件。副本标签和文件夹保持不变。',
    '更新副本',
  ))) return
  saving.value = true
  feedback.value = null
  try {
    const updated = await refreshKnowledgeCopy(current.id, current.version)
    await refreshLists()
    await openActiveEntry(updated.id)
    feedback.value = { text: '知识副本已更新，仍保留与来源日记的独立管理。', tone: 'success' }
  } catch (cause) {
    feedback.value = {
      text: isWorkspaceError(cause, 'KNOWLEDGE_COPY_SOURCE_UNAVAILABLE')
        ? '来源日记已不可用，暂时无法更新副本。'
        : '知识副本更新失败；当前正文未被覆盖，请刷新后重试。',
      tone: 'error',
    }
  } finally {
    saving.value = false
  }
}

async function removeEntryAttachment(item: EntryAttachment): Promise<void> {
  const panel = entryAttachments.value
  if (await askConfirmation('移除附件', `从当前条目移除「${item.name}」？`, '移除附件')) {
    panel?.remove(item)
  }
}

async function refreshLists(): Promise<void> {
  if (status.value !== 'ready') {
    return
  }

  const request = ++listRequest
  listLoading.value = true
  const [
    activeResult,
    trashResult,
    organizationResult,
    automaticResult,
    memoryReviewResult,
    sourcesResult,
    knowledgeOrganizationResult,
  ] = await Promise.allSettled([
    listEntries(false),
    listEntries(true),
    getOrganization(),
    getAutomaticOrganization(0),
    pendingReviews(),
    listKnowledgeSources(),
    getKnowledgeOrganization(),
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
  if (organizationResult.status === 'fulfilled') {
    organization.value = organizationResult.value
    if (categoryFilter.value && !organization.value.categories.includes(categoryFilter.value)) categoryFilter.value = ''
  } else {
    failed = true
  }
  automaticResults.value = automaticResult.status === 'fulfilled' ? automaticResult.value.records : []
  automaticPendingCount.value = automaticResult.status === 'fulfilled'
    ? automaticResults.value.filter(record => record.status === 'ready' || record.status === 'failed').length
    : null
  memoryPendingCount.value = memoryReviewResult.status === 'fulfilled' ? memoryReviewResult.value.length : null
  if (sourcesResult.status === 'fulfilled') {
    knowledgeSources.value = sourcesResult.value
    folderWatching.value = sourcesResult.value.some(source => source.enabled)
    if (activeKnowledgeSource.value && !sourcesResult.value.some(source => source.id === activeKnowledgeSource.value && source.enabled)) {
      activeKnowledgeSource.value = ''
    }
  }
  if (knowledgeOrganizationResult.status === 'fulfilled') {
    knowledgeOrganization.value = knowledgeOrganizationResult.value
    if (
      activeFolder.value
      && !knowledgeOrganization.value.folders.some(folder => folder.id === activeFolder.value)
    ) {
      activeFolder.value = ''
    }
  } else {
    failed = true
  }
  listError.value = failed ? '条目列表暂时无法更新。' : ''
  listLoading.value = false
  if (showingSearch.value) {
  runSearch()
  }
}

async function loadInitialLibrary(): Promise<void> {
  await prepareDraftRecovery()
  await refreshLists()
  // The global home is the stable startup scene. A recovered draft remains in
  // memory and is opened only when the user enters its content space.
  homeOpen.value = true
  homeList.value = false
}

async function prepareDraftRecovery(): Promise<void> {
  await loadLibraryPath()
  const path = libraryPath.value
  if (!path || recoveryLibrary === path) {
    preparingRecovery.value = false
    return
  }
  try {
    const stored = await draftStorage.read(path)
    recoveryMayExist = Boolean(stored)
    if (stored && !draft.value) {
      const recovered = stored.draft
      recovered.sourceReferences = []
      recovered.knowledgeCopy = null
      recovered.knowledgeCopies = []
      recovered.privacyLevel ??= recovered.private ? 'local_only' : 'normal'
      recovered.privacyFloor ??= null
      let latest: Entry | undefined
      if (isReady.value && recovered.id) {
        try {
          latest = await getEntry(recovered.id)
        } catch (error) {
          if (isWorkspaceError(error, 'ENTRY_NOT_FOUND')) {
            recovered.id = null
            recovered.version = null
            recovered.private = true
            recovered.privacyLevel = 'local_only'
          }
        }
      }
      if (latest?.deleted_at) {
        recovered.id = null
        recovered.version = null
        recovered.private ||= latest.private
        recovered.privacyFloor = null
      } else if (latest) {
        recovered.private ||= latest.private
        recovered.privacyFloor = latest.privacy_floor ?? null
        recovered.sourceReferences = latest.source_references ?? []
        currentMaterial.value = latest.material ?? null
      }
      if (latest?.private && recovered.privacyLevel !== 'local_only') {
        const latestLevel = latest.privacy_level ?? 'local_only'
        if (latestLevel !== 'normal') recovered.privacyLevel = latestLevel
      }
      recovered.privacyLevel = atLeastPrivacy(recovered.privacyLevel, recovered.privacyFloor)
      if (recovered.privacyLevel !== 'normal') recovered.private = true
      const alreadySaved = latest && !latest.deleted_at && snapshotsEqual(
        snapshotDraft(recovered), snapshotDraft(draftFromEntry(latest)),
      )
      if (alreadySaved) {
        await draftStorage.write(path, undefined)
        recoveryMayExist = false
      } else {
        cancelEntryLoad()
        view.value = 'active'
        draft.value = recovered
        baseline.value = stored.baseline
        selectedId.value = recovered.id
        editorDocumentKey.value = nextDocumentKey()
        if (latest && !latest.deleted_at && latest.version !== recovered.version) {
          conflictMessage.value = '已恢复本机草稿，正式条目已有较新版本。可以先复制草稿内容，再重新载入。'
        }
        setFeedback('已恢复本机草稿。')
      }
    }
    recoveryLibrary = path
    scheduleDraftRecovery()
  } catch {
    setFeedback('无法读取本机草稿。', 'error')
    draftRecoveryState.value = 'failed'
  } finally {
    preparingRecovery.value = false
  }
}

function flushDraftRecovery(): void {
  clearTimeout(recoveryTimer)
  recoveryTimer = undefined
  const path = recoveryLibrary
  if (!path) return
  const current = draft.value
  const savedBaseline = baseline.value
  const recoverable = current && current.kind !== 'memory' && savedBaseline && (isDirty.value || hasConflict.value)
    ? { draft: { ...current, sources: [], sourceReferences: [] }, baseline: { ...savedBaseline, sources: [] } }
    : undefined
  if (!recoverable && !recoveryMayExist) return
  recoveryMayExist = true
  const ticket = ++recoveryWrite
  void draftStorage.write(path, recoverable).then(() => {
    if (ticket !== recoveryWrite) return
    recoveryMayExist = Boolean(recoverable)
    if (draftRecoveryState.value !== 'pending') draftRecoveryState.value = recoverable ? 'saved' : ''
  }).catch(() => {
    if (ticket === recoveryWrite) draftRecoveryState.value = 'failed'
  })
}

function scheduleDraftRecovery(): void {
  if (!recoveryLibrary) return
  if (draft.value && draft.value.kind !== 'memory' && (isDirty.value || hasConflict.value)) {
    draftRecoveryState.value = 'pending'
    recoveryTimer ??= setTimeout(() => {
      draftRecoveryState.value = ''
      flushDraftRecovery()
    }, 400)
  } else {
    draftRecoveryState.value = ''
    flushDraftRecovery()
  }
}

function flushDraftWhenHidden(): void {
  if (document.visibilityState === 'hidden') {
    draftRecoveryState.value = ''
    flushDraftRecovery()
  }
}

async function openActiveEntry(id: string): Promise<void> {
  homeOpen.value = false
  const request = ++entryRequest
  cancelAutoSave()
  autofocusBody.value = false
  selectedId.value = id
  entryLoading.value = true
  draft.value = null
  baseline.value = null
  currentMaterial.value = null
  materialTextVisible.value = false
  trashedEntry.value = null
  conflictMessage.value = ''
  editorError.value = ''
  editorDocumentKey.value = nextDocumentKey()

  try {
    const entry = await getEntry(id)
    if (request !== entryRequest || selectedId.value !== id) {
      return
    }
    currentMaterial.value = entry.material ?? null
    materialTextVisible.value = !currentMaterial.value
    draft.value = draftFromEntry(entry)
    baseline.value = snapshotDraft(draft.value)
    editorMode.value = entry.kind === 'memory'
      ? 'source'
      : currentMaterial.value ? 'preview' : 'rich'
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
  cancelAutoSave()
  autofocusBody.value = false
  selectedId.value = id
  entryLoading.value = true
  draft.value = null
  baseline.value = null
  trashedEntry.value = null
  currentMaterial.value = null
  materialTextVisible.value = false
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

function cancelAutoSave(): void {
  if (autoSaveTimer !== undefined) {
    clearTimeout(autoSaveTimer)
    autoSaveTimer = undefined
  }
}

function canAutoSaveDraft(target: Draft | null): boolean {
  if (!target || !isReady.value || preparingRecovery.value || hasConflict.value || saving.value || memoryBusy.value) {
    return false
  }
  if (target.kind === 'journal') {
    return Boolean(target.title.trim() || target.body.trim())
  }
  if (target.kind === 'note') {
    return Boolean(target.title.trim())
  }
  if (target.kind === 'memory') {
    return Boolean(
      target.title.trim()
      && target.sources.length > 0
      && target.nature
      && (target.id || target.memoryType),
    )
  }
  return false
}

function scheduleAutoSave(): void {
  cancelAutoSave()
  const target = draft.value
  if (!target || !isDirty.value || !canAutoSaveDraft(target)) {
    return
  }
  autoSaveTimer = setTimeout(() => {
    autoSaveTimer = undefined
    if (draft.value === target && isDirty.value && canAutoSaveDraft(target)) {
      void saveDraft({ silent: true })
    }
  }, 1000)
}

function startNewDraft(kind: EntryKind, journalDate?: string, options?: { focusBody?: boolean }): void {
  cancelAutoSave()
  cancelEntryLoad()
  view.value = 'active'
  homeOpen.value = false
  selectedEmptyDate.value = null
  const next = emptyDraft(kind)
  if (kind === 'journal' && journalDate) next.eventDate = journalDate
  if (kind === 'journal') {
    journalSubView.value = 'journal'
    journalSelectedDate.value = next.eventDate || localToday()
  }
  draft.value = next
  baseline.value = snapshotDraft(next)
  editorMode.value = kind === 'memory' ? 'source' : 'rich'
  trashedEntry.value = null
  selectedId.value = null
  conflictMessage.value = ''
  editorError.value = ''
  const shouldFocusBody = options?.focusBody ?? (kind === 'journal')
  autofocusBody.value = shouldFocusBody
  editorDocumentKey.value = nextDocumentKey()
  void nextTick(() => {
    if (shouldFocusBody) editorSheet.value?.focusBody()
    else editorSheet.value?.focusTitle()
  })
}

async function requestNewEntry(kind: EntryKind, journalDate?: string): Promise<void> {
  const label = '新建' + entryKindLabels[kind]
  if (!(await confirmDiscardIfNeeded(label))) {
    return
  }
  navigationOpen.value = false
  browsingFilters.value = false
  kindFilter.value = kind
  startNewDraft(kind, journalDate)
}

// 首页主按钮：已有当日草稿时回到这份草稿，不再新建一份空白日记。
async function resumeJournal(): Promise<void> {
  if (journalDraftToday.value && draft.value) {
    homeOpen.value = false
    kindFilter.value = 'journal'
    return
  }
  await requestNewEntry('journal')
}

async function selectCalendarDate(date: string): Promise<void> {
  if (!isReady.value) return
  journalSubView.value = 'journal'
  journalSelectedDate.value = date
  const matches = activeEntries.value
    .filter(entry => entry.kind === 'journal' && entry.event_date === date)
    .sort((a, b) => b.updated_at.localeCompare(a.updated_at))
  if (matches.length) {
    selectedEmptyDate.value = null
    await selectEntry(matches[0])
    return
  }
  if (date === localToday()) {
    selectedEmptyDate.value = null
    await requestNewEntry('journal', date)
    return
  }
  if (!(await confirmDiscardIfNeeded('查看其他日期'))) return
  clearEditor()
  homeOpen.value = false
  kindFilter.value = 'journal'
  selectedEmptyDate.value = date
  navigationOpen.value = false
}

async function openCalendarJournal(entry: EntrySummary): Promise<void> {
  journalCalendarOpen.value = false
  await nextTick()
  await selectEntry(entry)
}

async function writeCalendarJournal(date: string): Promise<void> {
  journalCalendarOpen.value = false
  await nextTick()
  if (isReady.value) await requestNewEntry('journal', date)
}

async function switchView(next: ViewMode): Promise<void> {
  if (next === view.value) {
    return
  }
  if (!(await confirmDiscardIfNeeded(next === 'trash' ? '打开废纸篓' : '返回活动条目'))) {
    return
  }
  topBar.value?.clearSearch()
  view.value = next
  clearEditor()
  if (!compact.value) {
    navigationCollapsed.value = false
  }
  void nextTick(() => sidebar.value?.querySelector<HTMLButtonElement>('.library-heading button')?.focus())
  if (next === 'trash' && isReady.value) {
    void refreshLists()
  }
}

async function selectEntry(entry: EntrySummary): Promise<void> {
  if (view.value !== 'active' || !isReady.value) {
    return
  }
  selectedEmptyDate.value = null
  if (entry.kind === 'journal') {
    journalSubView.value = 'journal'
    if (entry.event_date && journalSelectedDate.value !== null) {
      journalSelectedDate.value = entry.event_date
    }
  }
  if (assistantOpen.value) closeAssistant()
  if (draft.value?.id === entry.id) {
    homeOpen.value = false
    kindFilter.value = entry.kind
    organizationView.value = 'active'
    categoryFilter.value = ''
    memoryTypeFilter.value = ''
    searchText.value = ''
    resetSearchFilters()
    searchFiltersOpen.value = false
    navigationOpen.value = false
    navigationCollapsed.value = false
    if (compact.value) {
      void nextTick(() => editorSheet.value?.focusTitle())
    }
    return
  }
  if (!(await confirmDiscardIfNeeded('打开其他条目'))) {
    return
  }
  const moduleChanged = kindFilter.value !== entry.kind
  if (moduleChanged) {
    kindFilter.value = entry.kind
    organizationView.value = 'active'
    activeFolder.value = ''
    activeKnowledgeSource.value = ''
    categoryFilter.value = ''
    memoryTypeFilter.value = ''
    searchText.value = ''
    resetSearchFilters()
    searchFiltersOpen.value = false
  }
  navigationOpen.value = false
  if (homeOpen.value && !homeList.value) {
    kindFilter.value = entry.kind
    searchText.value = ''
    resetSearchFilters()
    organizationView.value = 'active'
    categoryFilter.value = ''
    memoryTypeFilter.value = ''
    navigationCollapsed.value = false
  }
  await openActiveEntry(entry.id)
  if (compact.value) {
    editorSheet.value?.focusTitle()
  }
}

async function selectTrashedEntry(entry: EntrySummary): Promise<void> {
  if (view.value !== 'trash' || !isReady.value) {
    return
  }
  if (trashedEntry.value?.id === entry.id) {
    if (compact.value) {
      navigationOpen.value = false
      void nextTick(() => trashTitle.value?.focus())
    }
    return
  }
  if (!(await confirmDiscardIfNeeded('查看其他废纸篓条目'))) {
    return
  }
  navigationOpen.value = false
  await openTrashedEntry(entry.id)
  if (compact.value) {
    trashTitle.value?.focus()
  }
}

// 右键菜单只属于知识库中的资料行。其他区域由窗口级监听吞掉系统菜单。
function entryMenuAvailable(entry: DisplayEntry): boolean {
  return view.value === 'active'
    && activePage.value === 'knowledge'
    && !homeOpen.value
    && entry.kind === 'note'
}

function entryMenuBlocked(): boolean {
  return !isReady.value
    || libraryActionBusy.value
    || libraryWriteBusy.value
    || fileTransferBusy.value
    || Boolean(document.querySelector('dialog:modal'))
}

function openEntryContextMenu(event: MouseEvent, entry: DisplayEntry): void {
  if (!entryMenuAvailable(entry)) return
  event.preventDefault()
  event.stopPropagation()
  if (entryMenuBlocked()) return
  const row = event.currentTarget
  entryMenu.value = {
    entry,
    x: event.clientX,
    y: event.clientY,
    returnFocus: row instanceof HTMLElement
      ? row.querySelector<HTMLElement>('.entry-open')
      : null,
  }
}

// Shift+F10 和菜单键提供与右键等价的文件操作入口。
function handleEntryMenuKeydown(event: KeyboardEvent, entry: DisplayEntry): void {
  const contextKey = event.key === 'ContextMenu' || event.key === 'Apps'
  if (!contextKey && !(event.shiftKey && event.key === 'F10')) return
  if (!entryMenuAvailable(entry)) return
  event.preventDefault()
  event.stopPropagation()
  if (entryMenuBlocked()) return
  const trigger = event.currentTarget
  const rect = trigger instanceof HTMLElement ? trigger.getBoundingClientRect() : null
  entryMenu.value = {
    entry,
    x: rect ? rect.right - 28 : window.innerWidth / 2,
    y: rect ? rect.bottom - 4 : window.innerHeight / 2,
    returnFocus: trigger instanceof HTMLElement ? trigger : null,
  }
}

function closeEntryContextMenu(restoreFocus = false): void {
  const target = entryMenu.value?.returnFocus ?? null
  entryMenu.value = null
  if (!restoreFocus) return
  void nextTick(() => {
    if (target?.isConnected) target.focus({ preventScroll: true })
  })
}

function handleWindowContextMenu(event: MouseEvent): void {
  event.preventDefault()
  closeEntryContextMenu(false)
}

async function changeEntryOrganization(
  entry: DisplayEntry,
  action: 'favorite' | 'unfavorite' | 'archive' | 'unarchive',
): Promise<void> {
  if (
    !isReady.value
    || organizationBusy.value
    || libraryWriteBusy.value
    || fileTransferBusy.value
    || libraryActionBusy.value
  ) return
  organizationBusy.value = true
  feedback.value = null
  const title = entryDisplayTitle(entry)
  try {
    const next = await changeOrganization(action, [entry.id])
    await applyOrganization(next)
    const message = action === 'favorite'
      ? `已收藏「${title}」。`
      : action === 'unfavorite'
        ? `已取消收藏「${title}」。`
        : action === 'archive'
          ? `已归档「${title}」。`
          : `已取消归档「${title}」。`
    setFeedback(message, 'success')
  } catch {
    setFeedback('整理失败，文件可能已在别处变化。请刷新资料库后重试。', 'error')
  } finally {
    organizationBusy.value = false
  }
}

async function trashEntryFromMenu(entry: DisplayEntry): Promise<void> {
  if (
    view.value !== 'active'
    || !isReady.value
    || libraryActionBusy.value
    || libraryWriteBusy.value
    || fileTransferBusy.value
  ) return
  if (draft.value?.id === entry.id) {
    await trashCurrent()
    return
  }
  const label = `「${entryDisplayTitle(entry)}」`
  if (!(await askConfirmation(
    '移至废纸篓',
    `将${label}移至废纸篓？\n\n之后可在废纸篓中恢复。`,
    '移至废纸篓',
  ))) return
  if (trashing.value) return
  trashing.value = true
  feedback.value = null
  try {
    await trashEntry(entry.id, entry.version)
    if (selectedId.value === entry.id) {
      cancelEntryLoad()
      trashedEntry.value = null
      selectedId.value = null
      editorError.value = ''
    }
    await refreshLists()
    setFeedback(`已将${label}移至废纸篓。`, 'success')
  } catch (error) {
    if (isWorkspaceError(error, 'VERSION_CONFLICT')) {
      await refreshLists()
      setFeedback('移至废纸篓失败：文件已在别处更新，列表已刷新。', 'error')
    } else {
      setFeedback(`移至废纸篓失败：${describeError(error)}`, 'error')
    }
  } finally {
    trashing.value = false
  }
}

function runEntryMenuAction(action: string): void {
  const target = entryMenu.value?.entry
  if (!target) return
  closeEntryContextMenu(true)
  if (action === 'open') {
    void selectEntry(target)
  } else if (action === 'favorite' || action === 'unfavorite' || action === 'archive' || action === 'unarchive') {
    void changeEntryOrganization(target, action)
  } else if (action === 'trash') {
    void trashEntryFromMenu(target)
  }
}

watch([view, activePage, homeOpen], () => {
  if (entryMenu.value) closeEntryContextMenu(false)
})

function closeNavigation(): void {
  navigationOpen.value = false
  if (homeOpen.value) railButton.value?.focus()
  else navigationButton.value?.focus()
}

async function focusSearch(): Promise<void> {
  if (view.value !== 'active') {
    await switchView('active')
  }
  if (compact.value) {
    propertiesOpen.value = false
    navigationOpen.value = true
  } else if (navigationCollapsed.value) {
    navigationCollapsed.value = false
  }
  await nextTick()
  searchInput.value?.focus()
  searchInput.value?.select()
}

function clearSearchText(): void {
  searchText.value = ''
  searchInput.value?.focus()
}

function handleSearchKeys(event: KeyboardEvent): void {
  if (event.isComposing || event.keyCode === 229) {
    return
  }
  if (event.key === 'Escape' && (searchText.value || searchFiltersOpen.value)) {
    event.preventDefault()
    if (searchText.value) {
      clearSearchText()
    } else {
      searchFiltersOpen.value = false
    }
  } else if (event.key === 'ArrowDown') {
    const first = sidebar.value?.querySelector<HTMLButtonElement>('.entry-open:not(:disabled)')
    if (first) {
      event.preventDefault()
      first.focus()
    }
  }
}

async function nextSearchPage(): Promise<void> {
  const firstNew = searchResults.value.length
  if (await loadMoreSearchResults()) {
    await nextTick()
    sidebar.value?.querySelectorAll<HTMLButtonElement>('.entry-open')[firstNew]?.focus()
  }
}

function focusNavigationTarget(): void {
  const target =
    sidebar.value?.querySelector<HTMLElement>('[aria-current="true"]') ??
    sidebar.value?.querySelector<HTMLElement>('.entry-open:not(:disabled)') ??
    sidebar.value?.querySelector<HTMLElement>('.library-heading button')
  target?.focus()
}

function toggleNavigation(): void {
  railOpen.value = false
  if (compact.value) {
    if (navigationOpen.value) {
      closeNavigation()
      return
    }
    propertiesOpen.value = false
    navigationOpen.value = true
    void nextTick(focusNavigationTarget)
    return
  }
  navigationCollapsed.value = !listHidden.value
  if (homeOpen.value) homeList.value = !navigationCollapsed.value
}

function handleLibraryKeys(event: KeyboardEvent): void {
  if (!(event.target instanceof HTMLButtonElement) || !event.target.matches('.entry-open')) {
    return
  }
  if (event.key === 'Enter' && !event.isComposing) {
    event.preventDefault()
    if (!event.repeat) {
      event.target.click()
    }
    return
  }
  const rows = Array.from(sidebar.value?.querySelectorAll<HTMLButtonElement>('.entry-open:not(:disabled)') ?? [])
  const index = rows.indexOf(event.target)
  if (index < 0) {
    return
  }
  const target = {
    ArrowUp: rows[index - 1],
    ArrowDown: rows[index + 1],
    Home: rows[0],
    End: rows[rows.length - 1],
  }[event.key]
  if (target) {
    event.preventDefault()
    target.focus()
  }
}

function openProperties(_focusDate = false): void {
  propertiesOpen.value = true
  void nextTick(() => {
    const field = draft.value?.kind === 'memory'
      ? document.getElementById(draft.value.memoryType ? 'memory-nature' : 'memory-type')
      : dateInput.value
    field?.focus()
  })
}

function closeProperties(): void {
  propertiesOpen.value = false
  editorSheet.value?.focusPropertiesTrigger()
}

function toggleProperties(): void {
  if (propertiesOpen.value) {
    closeProperties()
  } else {
    journalContextOpen.value = false
    openProperties()
  }
}

function toggleJournalContext(): void {
  if (journalContextOpen.value) {
    journalContextOpen.value = false
  } else {
    if (propertiesOpen.value) propertiesOpen.value = false
    journalContextOpen.value = true
  }
}

function runFileCommand(command: string): void {
  switch (command) {
    case 'save': void saveDraft(); break
    case 'import': void handleImport('files'); break
    case 'chat_import': extensionPage.value = 'chat_import'; break
    case 'offsite': extensionPage.value = 'offsite'; break
    case 'access': extensionPage.value = 'access'; break
    case 'folder-watch': folderWatchOpen.value = true; break
    case 'import-folder': void handleImport('folder'); break
    case 'import-clipboard': void openClipboardImport(); break
    case 'import-web': openWebImport(); break
    case 'cloud-audit': cloudAuditOpen.value = true; break
    case 'model-settings': modelSettingsOpen.value = true; break
    case 'auto-organization': openAutomaticOrganization(); break
    case 'export': void handleExport(); break
    case 'backup': void handleBackup(); break
    case 'encrypted-backup': backupPasswordMode.value = 'create'; break
    case 'backup-schedule': backupScheduleOpen.value = true; break
    case 'restore-backup': void handleRestoreBackup(); break
    case 'restore-encrypted-backup': backupPasswordMode.value = 'restore'; break
    case 'encrypt-library': void handleEncryptLibrary(); break
    case 'open-library': void handleOpenLibrary(); break
    case 'rebuild-search': void rebuildSearch(); break
  }
}

async function rebuildSearch(): Promise<void> {
  if (!isReady.value || rebuildingSearch.value) {
    return
  }
  rebuildingSearch.value = true
  setFeedback('正在重建检索索引…')
  try {
    const { indexed } = await rebuildSearchIndex()
    if (showingSearch.value) {
      runSearch()
    }
    setFeedback(`检索索引已重建，共 ${indexed} 条条目。`, 'success')
  } catch {
    setFeedback('检索索引重建失败，请重试。', 'error')
  } finally {
    rebuildingSearch.value = false
  }
}

function runNewCommand(command: string): void {
  if (command === 'note' || command === 'journal' || command === 'memory') {
    void requestNewEntry(command)
  }
}

function updateCompactMode(event: MediaQueryListEvent): void {
  const hadSidebarFocus = Boolean(sidebar.value?.contains(document.activeElement))
  railOpen.value = false
  compact.value = event.matches
  navigationOpen.value = false
  if (hadSidebarFocus && (event.matches || navigationCollapsed.value)) {
    void nextTick(() => navigationButton.value?.focus())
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
  target.sourceReferences = entry.source_references ?? target.sourceReferences
  target.knowledgeCopy = entry.knowledge_copy ?? target.knowledgeCopy
  target.knowledgeCopies = entry.knowledge_copies ?? target.knowledgeCopies
  if (draft.value === target) {
    currentMaterial.value = entry.material ?? null
    if (!currentMaterial.value) materialTextVisible.value = true
  }

  if (adoptContent) {
    const privacyFloor = entry.privacy_floor ?? null
    const privacyLevel = atLeastPrivacy(
      entry.privacy_level ?? (entry.private ? 'local_only' : 'normal'),
      privacyFloor,
    )
    target.kind = entry.kind
    target.title = entry.title
    target.body = entry.body
    target.eventDate = entry.event_date ?? ''
    target.category = entry.category ?? ''
    target.tagsText = entry.tags.join('，')
    target.private = entry.private || privacyLevel !== 'normal'
    target.privacyLevel = privacyLevel
    target.privacyFloor = privacyFloor
    target.memoryType = entry.memory?.memory_type ?? ''
    target.nature = entry.memory?.nature ?? ''
    target.locked = entry.memory?.locked ?? false
    target.sources = entry.memory?.sources ?? []
    baseline.value = snapshotDraft(target)
  } else {
    if (entry.memory && entry.private) {
      target.private = true
      savedSnapshot.private = true
    }
    if (entry.memory) target.locked = entry.memory.locked
    if (entry.privacy_floor !== undefined) {
      target.privacyFloor = entry.privacy_floor
      const privacyLevel = atLeastPrivacy(target.privacyLevel, entry.privacy_floor)
      if (privacyLevel !== target.privacyLevel) {
        target.privacyLevel = privacyLevel
        target.private = true
        savedSnapshot.privacyLevel = privacyLevel
        savedSnapshot.private = true
      }
    }
    baseline.value = savedSnapshot
  }
}

async function saveDraft(options?: { silent?: boolean }): Promise<void> {
  const silent = options?.silent ?? false
  cancelAutoSave()
  const target = draft.value
  if (!target || saving.value || memoryBusy.value) {
    return
  }
  if (!target.title.trim() && (target.kind !== 'journal' || !target.body.trim())) {
    if (!silent) {
      setFeedback(target.kind === 'journal' ? '请填写日记正文，或添加一个标题。' : '请填写标题。', 'error')
      editorSheet.value?.focusTitle()
    }
    return
  }
  if (!isReady.value) {
    if (!silent) setFeedback('本地服务暂不可用，修改已保留在本页。', 'error')
    return
  }
  if (hasConflict.value) {
    if (!silent) setFeedback('请先重新加载服务器版本，再继续保存。', 'error')
    return
  }
  if (target.kind === 'memory' && !target.sources.length) {
    if (!silent) {
      setFeedback('请为记忆添加至少一条来源。', 'error')
      if (compact.value && propertiesOpen.value) closeProperties()
      void nextTick(() => memorySourcesEditor.value?.focusAdd())
    }
    return
  }
  if (target.privacyFloor) {
    target.privacyLevel = atLeastPrivacy(target.privacyLevel, target.privacyFloor)
    if (target.privacyLevel !== 'normal') target.private = true
  }

  const savedSnapshot = snapshotDraft(target)
  const wasNew = target.id === null
  let folderWarning = ''
  saving.value = true
  if (!silent) setFeedback('正在保存…')

  try {
    let saved: Entry
    if (target.id !== null && target.version === null) {
      setFeedback('缺少条目版本，请重新载入后再保存。', 'error')
      return
    }
    if (target.kind === 'memory') {
      if (!savedSnapshot.memoryType && !target.id) {
        setFeedback('请选择记忆类型。', 'error')
        openProperties()
        return
      }
      if (!savedSnapshot.nature) {
        setFeedback('请选择记忆的信息性质。', 'error')
        openProperties()
        return
      }
      const memory: MemoryWriteData = {
        ...writeData(target), kind: 'memory', memory_type: savedSnapshot.memoryType || null, nature: savedSnapshot.nature, sources: savedSnapshot.sources,
      }
      saved = target.id === null || target.version === null
        ? await createMemory(memory)
        : await updateMemory(target.id, { ...memory, expected_version: target.version })
    } else if (target.id === null) {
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

    if (
      saved.kind === 'note'
      && wasNew
      && activeFolder.value
      && activeFolder.value !== knowledgeOrganization.value.inbox_id
    ) {
      try {
        knowledgeOrganization.value = await assignKnowledgeFolder(activeFolder.value, [saved.id])
      } catch {
        folderWarning = '资料已保存，但未能放入所选文件夹；它仍在收集箱中。'
      }
    }
    await refreshLists()
    if (!silent || folderWarning) {
      const kindLabel = entryKindLabels[saved.kind]
      setFeedback(
        folderWarning || `${wasNew ? '已创建' : '已保存'}${kindLabel}${saved.title ? `「${saved.title}」` : '（无题）'}。`,
        folderWarning ? 'error' : 'success',
      )
    }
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

function showEntryHistory(entry: { id: string | null; version: number | null; kind: EntryKind }): void {
  if (entry.id && entry.version !== null) {
    historyTarget.value = { id: entry.id, version: entry.version, kind: entry.kind }
  }
}

async function applyRestoredRevision(entry: Entry): Promise<void> {
  historyTarget.value = null
  if (draft.value?.id === entry.id) {
    draft.value = draftFromEntry(entry)
    baseline.value = snapshotDraft(draft.value)
    editorDocumentKey.value = nextDocumentKey()
  }
  await refreshLists()
  setFeedback('已将历史版本恢复为新的当前版本。', 'success')
}

async function toggleMemoryLock(): Promise<void> {
  const target = draft.value
  if (!target?.id || target.version === null || saving.value || memoryBusy.value) return
  memoryBusy.value = true
  try {
    const entry = await lockMemory(target.id, !target.locked, target.version)
    if (draft.value === target && entry.memory) {
      target.version = entry.version
      target.locked = entry.memory.locked
    }
    setFeedback(entry.memory?.locked ? '已锁定记忆。' : '已解除锁定。', 'success')
  } catch (error) {
    setFeedback(`锁定状态更新失败：${describeError(error)}`, 'error')
  } finally {
    memoryBusy.value = false
  }
}

async function forgetSelectedMemory(entry: { id: string | null; version: number | null; title: string }): Promise<void> {
  if (!entry.id || entry.version === null || saving.value || memoryBusy.value) return
  const id = entry.id
  const version = entry.version
  const message = `「${entry.title}」将从列表、检索和普通导出中移除，废纸篓无法恢复。原始资料会保留。`
  if (!(await askConfirmation('遗忘记忆', message, '遗忘'))) return
  memoryBusy.value = true
  try {
    await forgetMemory(id, version)
    if (selectedId.value === id) clearEditor()
    await refreshLists()
    setFeedback('已遗忘记忆。', 'success')
  } catch (error) {
    setFeedback(`遗忘失败：${describeError(error)}`, 'error')
  } finally {
    memoryBusy.value = false
  }
}

async function openEvolutionEntry(id: string): Promise<void> {
  evolutionId.value = null
  await nextTick()
  openMemorySource(id)
}

async function applyMemoryMerge(entry: Entry): Promise<void> {
  evolutionId.value = null
  await refreshLists()
  await openActiveEntry(entry.id)
  setFeedback(`已合并记忆「${entry.title}」。`, 'success')
}

function openMemorySource(id: string): void {
  const entry = activeEntries.value.find((item) => item.id === id)
  if (entry) {
    void selectEntry(entry)
  } else {
    setFeedback('来源已不可用，请刷新条目后重试。', 'error')
  }
}

function showEntryRelationships(id: string): void {
  const entry = activeEntries.value.find((item) => item.id === id)
  if (entry) {
    relationshipTarget.value = { entry: { kind: 'entry', id, label: entry.title, item_kind: entry.kind } }
  }
}

async function openGraphNode(node: { kind: 'entry' | 'entity'; id: string }) {
  graphOrigin.value = null
  await nextTick()
  if (node.kind === 'entry') await openRelatedEntry(node.id)
  else relationshipTarget.value = { entry: null, entityId: node.id }
}

async function openRelatedEntry(id: string): Promise<void> {
  relationshipTarget.value = null
  const entry = activeEntries.value.find((item) => item.id === id)
  if (!entry) {
    setFeedback('关联条目已不可用，请刷新后重试。', 'error')
    return
  }
  if (view.value === 'trash') await switchView('active')
  await selectEntry(entry)
}

async function openTimelineEntry(id: string): Promise<void> {
  timelineOpen.value = false
  await nextTick()
  const entry = activeEntries.value.find((item) => item.id === id)
  if (!entry) {
    setFeedback('时间线条目已不可用，请刷新后重试。', 'error')
    return
  }
  await selectEntry(entry)
}

function openTimelineWorkspace(): void {
  if (!isReady.value) {
    return
  }
  questionsOpen.value = false
  conversationsOpen.value = false
  summaryTarget.value = null
  memoryCandidateTarget.value = null
  timelineOpen.value = true
}

function openQuestionsWorkspace(): void {
  if (!isReady.value || fileTransferBusy.value || libraryActionBusy.value || libraryWriteBusy.value) {
    return
  }
  conversationsOpen.value = false
  timelineOpen.value = false
  summaryTarget.value = null
  memoryCandidateTarget.value = null
  questionsOpen.value = true
}

function openConversationsWorkspace(): void {
  if (!isReady.value || fileTransferBusy.value || libraryActionBusy.value || libraryWriteBusy.value) {
    return
  }
  questionsOpen.value = false
  timelineOpen.value = false
  summaryTarget.value = null
  memoryCandidateTarget.value = null
  navigationOpen.value = false
  conversationsOpen.value = true
}

async function openQuestionSource(source: { entry_id: string; version: number | null }): Promise<void> {
  questionsOpen.value = false
  conversationsOpen.value = false
  if (!isReady.value) {
    setFeedback('本地服务暂不可用，未能打开引用条目。', 'error')
    return
  }
  try {
    const entry = await getEntry(source.entry_id)
    if (entry.deleted_at !== null) {
      setFeedback('引用条目已移至废纸篓。', 'error')
      return
    }
    await selectEntry(entry)
    if (draft.value?.id === source.entry_id && source.version !== null && entry.version !== source.version) {
      setFeedback('引用原文已更新，可与保存时的片段对照。', 'info')
    }
  } catch {
    setFeedback('引用条目已不可用，请重新查找资料。', 'error')
  }
}

function openSummaryWorkspace(): void {
  const current = draft.value
  if (!current?.id || current.version === null || summaryUnavailableReason.value) {
    return
  }
  questionsOpen.value = false
  conversationsOpen.value = false
  timelineOpen.value = false
  memoryCandidateTarget.value = null
  summaryTarget.value = { entryId: current.id, version: current.version, privacyLevel: current.privacyLevel }
}

function openMemoryCandidateWorkspace(): void {
  const current = draft.value
  if (
    !current?.id ||
    current.version === null ||
    memoryCandidateUnavailableReason.value
  ) {
    return
  }
  questionsOpen.value = false
  conversationsOpen.value = false
  timelineOpen.value = false
  summaryTarget.value = null
  memoryCandidateTarget.value = { entryId: current.id, version: current.version, privacyLevel: current.privacyLevel }
}

// 正文工具栏收敛为三组：常驻动作、整理菜单和版本菜单，避免一排按钮形成工具面板感。
const contentCommands = computed<ReadonlyArray<{ id: string; label: string; disabled?: boolean }>>(() => {
  const current = draft.value
  if (!current) return []
  const items: { id: string; label: string; disabled?: boolean }[] = []
  if (current.kind === 'journal') {
    items.push({ id: 'copy', label: '收进知识库', disabled: workflowUnavailableReason('收进知识库') !== '' })
  }
  if (current.id) items.push({ id: 'relations', label: '关系' })
  if (current.kind !== 'memory') {
    items.push({ id: 'summary', label: '摘要', disabled: summaryUnavailableReason.value !== '' })
    items.push({
      id: 'memory-candidate',
      label: '待确认记忆',
      disabled: memoryCandidateUnavailableReason.value !== '',
    })
  }
  if (current.id && current.kind === 'memory') items.push({ id: 'evolution', label: '演变' })
  return items
})

// “更多”菜单收录低频与管理操作：历史版本、查看 Markdown 源码、删除与遗忘。
const moreCommands = computed<
  ReadonlyArray<{ id: string; label: string; disabled?: boolean; danger?: boolean; separatorBefore?: boolean }>
>(() => {
  const current = draft.value
  if (!current) return []
  const items: { id: string; label: string; disabled?: boolean; danger?: boolean; separatorBefore?: boolean }[] = []
  if (current.id) {
    items.push({ id: 'history', label: '历史版本' })
  }
  if (!isMaterialEntry.value && current.kind !== 'memory') {
    items.push({
      id: 'toggle-source',
      label: editorMode.value === 'source' ? '返回所见即所得' : '查看 Markdown 源码',
    })
  }
  if (current.id) {
    items.push({
      id: 'trash',
      label: '移至废纸篓…',
      danger: true,
      separatorBefore: items.length > 0,
      disabled: !canTrash.value || trashing.value,
    })
    if (current.kind === 'memory') {
      items.push({
        id: 'forget',
        label: '遗忘记忆…',
        danger: true,
        disabled: !canTrash.value || memoryBusy.value,
      })
    }
  }
  return items
})

function runContentCommand(id: string): void {
  const current = draft.value
  if (!current) return
  if (id === 'copy') {
    journalCopyOpen.value = true
    return
  }
  if (!current.id) return
  if (id === 'relations') showEntryRelationships(current.id)
  else if (id === 'summary') openSummaryWorkspace()
  else if (id === 'memory-candidate') openMemoryCandidateWorkspace()
  else if (id === 'evolution') evolutionId.value = current.id
}

function runMoreCommand(id: string): void {
  if (id === 'history' && draft.value) {
    showEntryHistory(draft.value)
    return
  }
  if (id === 'toggle-source') {
    editorMode.value = editorMode.value === 'source' ? 'rich' : 'source'
    return
  }
  if (id === 'trash') {
    void trashCurrent()
    return
  }
  if (id === 'forget' && draft.value) void forgetSelectedMemory(draft.value)
}

function summaryDraftTitle(result: SummaryResult): string {
  const text = result.text.trim().replace(/\s+/g, ' ') ||
    result.source.title.trim() || '摘要'
  return Array.from(text.normalize('NFC')).slice(0, 300).join('')
}

function memoryCandidateDraftTitle(result: CandidateResult): string {
  const text = result.candidate?.title.trim() || result.source.title.trim() || '记忆候选'
  return Array.from(text.normalize('NFC')).slice(0, 300).join('')
}

async function openSourcedMemoryDraft(
  action: string,
  title: string,
  body: string,
  source: MemorySource,
  success: string,
): Promise<void> {
  if (!(await confirmDiscardIfNeeded(action))) {
    return
  }
  if (!isReady.value) {
    setFeedback('本地服务暂不可用，未能创建记忆草稿。', 'error')
    return
  }
  startNewDraft('memory')
  if (kindFilter.value !== 'all' && kindFilter.value !== 'memory') {
    kindFilter.value = 'memory'
  }
  const next = draft.value
  if (!next) {
    return
  }
  next.title = title
  next.body = body
  next.nature = 'inference'
  next.sources = [source]
  setFeedback(success, 'success')
}

async function useSummaryAsDraft(result: SummaryResult): Promise<void> {
  summaryTarget.value = null
  await openSourcedMemoryDraft(
    '使用摘要作为记忆草稿',
    summaryDraftTitle(result),
    result.text,
    result.source,
    '已根据摘要创建记忆草稿，请确认内容后保存。',
  )
}

async function useMemoryCandidateAsDraft(result: CandidateResult): Promise<void> {
  memoryCandidateTarget.value = null
  if (!result.candidate) {
    return
  }
  await openSourcedMemoryDraft(
    '使用记忆候选作为记忆草稿',
    memoryCandidateDraftTitle(result),
    result.candidate.body,
    result.source,
    '已根据记忆候选创建记忆草稿，请确认内容后保存。',
  )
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
    setFeedback(`已恢复「${entryDisplayTitle(entry)}」。`, 'success')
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

// 回收站按模块分组批量处理：整组恢复或永久删除，删除前明确列出数量。
const trashGroupBusy = ref('')

async function restoreTrashGroup(group: { id: string; label: string; entries: DisplayEntry[] }): Promise<void> {
  if (trashGroupBusy.value || !group.entries.length || !isReady.value) return
  const ids = group.entries.map(entry => entry.id)
  if (!(await askConfirmation(
    `恢复${group.label}`,
    `把回收站中的 ${ids.length} 条${group.label}内容恢复到原位置？`,
    '全部恢复',
  ))) return
  trashGroupBusy.value = group.id
  try {
    const result = await bulkEntries('restore', ids)
    trashedEntry.value = null
    selectedId.value = null
    await refreshLists()
    setFeedback(`已恢复 ${result.ids.length} 条${group.label}内容。`, 'success')
  } catch (error) {
    await refreshLists()
    setFeedback(`批量恢复失败：${describeError(error)}`, 'error')
  } finally {
    trashGroupBusy.value = ''
  }
}

async function purgeTrashGroup(group: { id: string; label: string; entries: DisplayEntry[] }): Promise<void> {
  if (trashGroupBusy.value || !group.entries.length || !isReady.value) return
  const ids = group.entries.map(entry => entry.id)
  if (!(await askConfirmation(
    `永久删除${group.label}`,
    `永久删除回收站中的 ${ids.length} 条${group.label}内容？\n\n`
      + '删除后无法恢复；资料库中的原件、附件和检索记录会同时清除，'
      + '被其他记忆或知识副本引用的条目会被拒绝删除。',
    '永久删除',
  ))) return
  trashGroupBusy.value = group.id
  try {
    const result = await bulkEntries('purge', ids)
    trashedEntry.value = null
    selectedId.value = null
    await refreshLists()
    const files = result.purged_files ? `，清理 ${result.purged_files} 个原件文件` : ''
    setFeedback(`已永久删除 ${result.ids.length} 条${group.label}内容${files}。`, 'success')
  } catch (error) {
    await refreshLists()
    if (isWorkspaceError(error, 'ENTRY_HAS_DEPENDENTS')) {
      setFeedback('有内容仍被记忆或知识副本引用，已保留；请先处理相关副本再删除。', 'error')
    } else {
      setFeedback(`永久删除失败：${describeError(error)}`, 'error')
    }
  } finally {
    trashGroupBusy.value = ''
  }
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
  void nextTick(() => (importBusy.value ? importDialogRef.value : importCloseRef.value)?.focus())
}

function closeImportDialog(): void {
  if (importBusy.value) return
  importDialogOpen.value = false
  importResults.value = null
  void nextTick(() => {
    if (lastFocus?.isConnected) {
      lastFocus.focus()
    } else {
      document.querySelector<HTMLButtonElement>('.commandbar [aria-haspopup="menu"]')?.focus()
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
  if (preparingRecovery.value) return
  if (event.defaultPrevented || event.isComposing || document.querySelector('dialog:modal')) {
    return
  }
  if (entryMenu.value) return
  if (libraryActionBusy.value || backupBusy.value) {
    return
  }
  if (event.key === 'Escape') {
    if (assistantOpen.value) {
      event.preventDefault()
      closeAssistant()
    } else if (railOpen.value) {
      event.preventDefault()
      toggleRail()
    } else if (workspacePage.value) {
      event.preventDefault()
      void leaveWorkspacePage()
    } else if (management.value) {
      event.preventDefault()
      management.value = null
    } else if (importDialogOpen.value) {
      event.preventDefault()
      closeImportDialog()
    } else if (navigationOpen.value) {
      event.preventDefault()
      closeNavigation()
    } else if (propertiesOpen.value) {
      event.preventDefault()
      closeProperties()
    }
    return
  }
  if (importDialogOpen.value || !event.ctrlKey || event.altKey || event.metaKey) {
    return
  }
  switch (event.key.toLowerCase()) {
    case 'f':
      if (!event.shiftKey) {
        event.preventDefault()
        if (!event.repeat) void searchFromBar()
      }
      break
    case 'n':
      event.preventDefault()
      if (!event.repeat) {
        void newFromBar(event.shiftKey ? 'journal' : 'note')
      }
      break
    case 's':
      if (!event.shiftKey) {
        event.preventDefault()
        if (!event.repeat && !navigationOpen.value && !workspacePage.value && !management.value) {
          void saveDraft()
        }
      }
      break
  }
}

async function handleImport(mode: ImportMode): Promise<void> {
  if (!isReady.value || importBusy.value) {
    return
  }

  importBusy.value = true
  importProgress.value = null
  setFeedback(mode === 'retry' ? '正在重试失败项目…' : '正在选择要导入的资料…')
  try {
    const results = await importEntries(mode, (progress) => {
      if (progress.completed === 0) {
        if (!importDialogOpen.value) openImportDialog([])
        else importResults.value = []
      }
      importProgress.value = progress
      if (progress.result) importResults.value?.push(progress.result)
    })
    if (results === null) {
      setFeedback('已取消导入。')
      return
    }
    if (results.length === 0) {
      setFeedback('没有找到可导入的文件。')
      return
    }

    let folderWarning = ''
    const importedIds = results
      .filter(result =>
        result.id
        && (result.status === 'imported' || result.status === 'duplicate'),
      )
      .map(result => result.id as string)
    if (
      importedIds.length
      && activeFolder.value
      && activeFolder.value !== knowledgeOrganization.value.inbox_id
    ) {
      try {
        knowledgeOrganization.value = await assignKnowledgeFolder(activeFolder.value, importedIds)
      } catch {
        folderWarning = '资料已导入，但未能放入当前文件夹；仍保留在收集箱。'
      }
    }
    restoredImportIds.value = []
    await refreshLists()
    if (importDialogOpen.value) importResults.value = results
    else openImportDialog(results)
    const failed = results.filter((result) => result.status === 'failed').length
    if (folderWarning) {
      setFeedback(folderWarning, 'error')
    } else if (failed > 0) {
      setFeedback(`导入完成：${results.length} 个文件，${failed} 个失败。`, 'error')
    } else {
      setFeedback(`导入完成：共处理 ${results.length} 个文件。`, 'success')
    }
  } catch (error) {
    setFeedback(isWorkspaceError(error, 'IMPORT_FOLDER_TOO_LARGE')
      ? '此文件夹含有超过 5,000 个可导入文件，请分目录导入。'
      : `导入未完成：${describeError(error)}`, 'error')
  } finally {
    importBusy.value = false
    importProgress.value = null
    if (importDialogOpen.value) void nextTick(() => importCloseRef.value?.focus())
  }
}

function openWebImport(): void {
  if (!isReady.value || libraryActionBusy.value || libraryWriteBusy.value || fileTransferBusy.value) return
  webImportUrl.value = ''
  webImportError.value = ''
  webImportDialog.value?.showModal()
}

async function submitWebImport(): Promise<void> {
  const url = webImportUrl.value.trim()
  if (!url || !isReady.value || libraryActionBusy.value || libraryWriteBusy.value || fileTransferBusy.value) return
  importBusy.value = true
  webImportError.value = ''
  try {
    const result = await importWebPage(url)
    if (result.status === 'failed') {
      const detail = result.detail ?? ''
      webImportError.value = webImportErrorText[detail] ?? importErrorText[detail] ?? '网页导入失败，请重试。'
      return
    }
    if (
      result.id
      && activeFolder.value
      && activeFolder.value !== knowledgeOrganization.value.inbox_id
    ) {
      knowledgeOrganization.value = await assignKnowledgeFolder(activeFolder.value, [result.id])
    }
    restoredImportIds.value = []
    await refreshLists()
    webImportDialog.value?.close()
    webImportUrl.value = ''
    openImportDialog([result])
  } catch (error) {
    webImportError.value = `网页导入未完成。 ${describeError(error)}`
  } finally {
    importBusy.value = false
    if (importDialogOpen.value) void nextTick(() => importCloseRef.value?.focus())
  }
}

async function openClipboardImport(): Promise<void> {
  if (!isReady.value || libraryWriteBusy.value || fileTransferBusy.value) return
  if (!(await confirmDiscardIfNeeded('导入剪贴板'))) return
  clipboardTitle.value = ''
  clipboardBody.value = ''
  clipboardError.value = ''
  clipboardDialog.value?.showModal()
}

async function saveClipboardImport(): Promise<void> {
  if (clipboardBusy.value || !clipboardBody.value.trim() || !isReady.value) return
  clipboardBusy.value = true
  clipboardError.value = ''
  try {
    const firstLine = clipboardBody.value.split(/\r?\n/).find((line) => line.trim())?.trim()
    const title = clipboardTitle.value.trim() || Array.from(firstLine || '剪贴板资料').slice(0, 300).join('')
    const entry = await createEntry({
      kind: 'note', title, body: clipboardBody.value, event_date: null, category: null, tags: [], private: false,
    })
    if (activeFolder.value && activeFolder.value !== knowledgeOrganization.value.inbox_id) {
      knowledgeOrganization.value = await assignKnowledgeFolder(activeFolder.value, [entry.id])
    }
    clipboardDialog.value?.close()
    clipboardBody.value = ''
    clipboardTitle.value = ''
    view.value = 'active'
    kindFilter.value = 'all'
    navigationOpen.value = false
    await openActiveEntry(entry.id)
    await refreshLists()
    setFeedback('已导入剪贴板资料。', 'success')
  } catch (error) {
    clipboardError.value = `导入剪贴板失败：${describeError(error)}`
  } finally {
    clipboardBusy.value = false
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
  kindFilter.value = 'all'
  navigationOpen.value = false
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
  const count = privateCount === undefined ? '存在私密条目、实体或关系' : `有 ${privateCount} 条私密条目，且可能包含私密实体或关系`
  return askConfirmation(
    '确认导出私密内容',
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
  setFeedback(includePrivate ? '正在导出（含私密内容）…' : '正在导出资料库…')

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

async function loadLibraryPath(): Promise<void> {
  const request = ++libraryPathRequest
  try {
    const path = await workspaceLibraryPath()
    if (request !== libraryPathRequest) {
      return
    }
    if (path) {
      libraryPath.value = path
      libraryPathError.value = false
      await loadLibraryEncryption()
    } else {
      libraryPathError.value = true
    }
  } catch {
    if (request === libraryPathRequest) {
      libraryPathError.value = true
    }
  }
}

async function loadLibraryEncryption(): Promise<void> {
  const request = ++libraryEncryptionRequest
  try {
    const encrypted = await workspaceIsEncrypted()
    if (request === libraryEncryptionRequest) {
      libraryEncrypted.value = encrypted === true
    }
  } catch {
    if (request === libraryEncryptionRequest) {
      libraryEncrypted.value = false
    }
  }
}

function resetLibraryState(): void {
  listRequest += 1
  libraryEncryptionRequest += 1
  listLoading.value = false
  listError.value = ''
  activeEntries.value = []
  trashedEntries.value = []
  organization.value = { categories: [], entries: {} }
  knowledgeOrganization.value = {
    folders: [],
    assignments: {},
    inbox_id: '00000000-0000-4000-8000-000000000001',
  }
  organizationView.value = 'active'
  categoryFilter.value = ''
  activeFolder.value = ''
  memoryTypeFilter.value = ''
  organizationOpen.value = false
  clearEditor()
  view.value = 'active'
  kindFilter.value = 'all'
  searchText.value = ''
  resetSearchFilters()
  runSearch()
  searchFiltersOpen.value = false
  navigationOpen.value = false
  propertiesOpen.value = false
  historyTarget.value = null
  evolutionId.value = null
  relationshipTarget.value = null
  timelineOpen.value = false
  journalCalendarOpen.value = false
  questionsOpen.value = false
  conversationsOpen.value = false
  cloudAuditOpen.value = false
  modelSettingsOpen.value = false
  autoOrganizationOpen.value = false
  extensionPage.value = null
  folderWatchOpen.value = false
  folderWatching.value = false
  knowledgeSources.value = []
  activeKnowledgeSource.value = ''
  addMaterialOpen.value = false
  journalCopyOpen.value = false
  backupScheduleOpen.value = false
  backupPasswordMode.value = null
  summaryTarget.value = null
  memoryCandidateTarget.value = null
  importDialogOpen.value = false
  importResults.value = null
  restoredImportIds.value = []
  restoringImportId.value = null
}

async function switchLibrary(
  restored: boolean,
  label = restored ? '恢复的资料库' : '其他资料库',
): Promise<void> {
  if (libraryActionBusy.value || libraryWriteBusy.value || (!restored && fileTransferBusy.value)) {
    return
  }
  if (!(await confirmDiscardIfNeeded(`打开${label}`))) {
    return
  }

  libraryActionBusy.value = true
  switchingMessage.value = restored ? `正在打开${label}…` : '正在切换资料库…'
  void nextTick(() => switchingOverlay.value?.focus())
  try {
    const result = await openWorkspaceLibrary(restored)
    if (result === null) {
      setFeedback('已取消打开资料库。')
      return
    }
    if (result.path === libraryPath.value && isReady.value) {
      setFeedback('当前资料库已打开。')
      return
    }
    const previousRecoveryLibrary = recoveryLibrary
    clearTimeout(recoveryTimer)
    recoveryTimer = undefined
    recoveryWrite += 1
    recoveryLibrary = null
    draftRecoveryState.value = ''
    if (previousRecoveryLibrary && recoveryMayExist) {
      void draftStorage.write(previousRecoveryLibrary, undefined).catch(() => {
        setFeedback('上一个资料库的本机草稿未能清除。', 'error')
      })
    }
    recoveryMayExist = false
    libraryPathRequest += 1
    libraryPath.value = result.path
    libraryPathError.value = false
    resetLibraryState()
    status.value = 'ready'
    await loadInitialLibrary()
    setFeedback(`已切换到资料库：${result.path}`, 'success')
  } catch {
    setFeedback('打开资料库失败，当前资料库保持不变。', 'error')
  } finally {
    libraryActionBusy.value = false
  }
}

function confirmBackupPassword(password: string): void {
  const mode = backupPasswordMode.value
  backupPasswordMode.value = null
  if (mode === 'create') {
    void handleBackup(password)
  } else if (mode === 'restore') {
    void handleRestoreBackup(password)
  }
}

function confirmPrivateBackup(encrypted = false): Promise<boolean> {
  return askConfirmation(
    '确认备份私密内容',
    encrypted
      ? '加密备份将包含私密内容。继续后请再次选择保存位置。'
      : '资料库中包含私密内容，完整备份文件未经加密。继续后请再次选择保存位置。',
    '继续备份',
  )
}

function describeBackup(result: BackupOutcome, action: '备份' | '恢复', encrypted = false): string {
  const counts = `${result.entries} 条条目，${result.originals} 个原件`
  if (action === '恢复') {
    return `已从${encrypted ? '加密备份' : '备份'}恢复 ${counts} 到：${result.path}。原资料库仍然保留。`
  }
  return `已创建${encrypted ? '加密备份' : '完整备份'}（${counts}）：${result.path}`
}

async function handleBackup(password?: string): Promise<void> {
  const encrypted = password !== undefined
  if (!isReady.value || fileTransferBusy.value || libraryActionBusy.value) {
    return
  }

  backupBusy.value = true
  setFeedback(encrypted ? '正在创建加密备份…' : '正在创建完整备份…')
  try {
    const result = await backupWorkspace(false, password)
    if (result === null) {
      setFeedback('已取消备份。')
      return
    }
    setFeedback(describeBackup(result, '备份', encrypted), 'success')
  } catch (error) {
    if (!isWorkspaceError(error, 'PRIVATE_CONFIRMATION_REQUIRED')) {
      setFeedback(backupError(error), 'error')
      return
    }
    if (!(await confirmPrivateBackup(encrypted))) {
      setFeedback('已取消备份。')
      return
    }
    setFeedback(encrypted
      ? '正在创建加密备份（含私密内容），请再次选择保存位置…'
      : '正在创建完整备份（含私密内容），请再次选择保存位置…')
    try {
      const result = await backupWorkspace(true, password)
      if (result === null) {
        setFeedback('已取消备份。')
        return
      }
      setFeedback(describeBackup(result, '备份', encrypted), 'success')
    } catch (retryError) {
      setFeedback(backupError(retryError), 'error')
    }
  } finally {
    backupBusy.value = false
  }
}

function backupError(error: unknown): string {
  if (isWorkspaceError(error, 'BACKUP_PATH_INVALID')) {
    return '请选择当前资料库目录以外的保存位置。'
  }
  if (isWorkspaceError(error, 'BACKUP_PASSWORD_INVALID')) {
    return '无法创建加密备份，请检查密码是否符合要求。'
  }
  if (isWorkspaceError(error, 'BACKUP_ORIGINAL_UNAVAILABLE')) {
    return '备份失败。资料库中的原件缺失或校验失败。'
  }
  return '完整备份失败，请检查保存位置后重试。'
}

async function handleRestoreBackup(password?: string): Promise<void> {
  const encrypted = password !== undefined
  if (!isReady.value || fileTransferBusy.value || libraryActionBusy.value) {
    return
  }

  restoreBackupBusy.value = true
  setFeedback(encrypted ? '正在从加密备份恢复…' : '正在从备份恢复…')
  try {
    const result = await restoreWorkspaceBackup(password)
    if (result === null) {
      setFeedback('已取消恢复。')
      return
    }
    setFeedback(describeBackup(result, '恢复', encrypted), 'success')
    const openRestored = await askConfirmation(
      '恢复完成',
      `备份已恢复到：${result.path}\n\n原资料库仍然保留。选择「打开恢复的资料库」将切换到新资料库，未保存的修改会按提示处理；选择「取消」则留在当前资料库。`,
      '打开恢复的资料库',
    )
    if (openRestored) {
      await switchLibrary(true)
    }
  } catch (error) {
    const message = isWorkspaceError(error, 'RESTORE_DECRYPT_FAILED') || isWorkspaceError(error, 'BACKUP_PASSWORD_INVALID')
      ? '密码不正确，或加密备份已损坏。'
      : isWorkspaceError(error, 'RESTORE_UNSUPPORTED_VERSION')
        ? '当前版本无法打开此备份。'
        : isWorkspaceError(error, 'BACKUP_PATH_INVALID') || isWorkspaceError(error, 'FILE_PATH_INVALID')
          ? '请选择有效的备份文件和恢复位置。'
          : isWorkspaceError(error, 'RESTORE_INVALID')
            ? '备份校验失败，或选择的恢复位置不可用。'
            : '从备份恢复失败，请检查恢复位置和磁盘空间。'
    setFeedback(message, 'error')
  } finally {
    restoreBackupBusy.value = false
  }
}

function encryptLibraryError(error: unknown): string {
  if (isWorkspaceError(error, 'LIBRARY_ALREADY_ENCRYPTED')) {
    return '当前资料库已加密，不能重复创建加密副本。'
  }
  if (isWorkspaceError(error, 'BACKUP_PATH_INVALID') || isWorkspaceError(error, 'FILE_PATH_INVALID')) {
    return '请选择有效的保存位置。'
  }
  if (isWorkspaceError(error, 'ENCRYPT_LIBRARY_FAILED') || isWorkspaceError(error, 'BACKUP_FAILED')) {
    return '创建加密资料库副本失败，请检查保存位置和磁盘空间。'
  }
  return '创建加密资料库副本失败，请重试。'
}

function confirmEncryptLibrary(): Promise<boolean> {
  return askConfirmation(
    '创建加密资料库副本',
    '将复制已保存的内容，包括私密资料和废纸篓。未保存的修改不在副本中。\n\n' +
      '原资料库仍保持明文，不会被覆盖或删除。副本仅能在本机 Windows 当前账户下自动解锁，' +
      '不会生成 Markdown 明文副本或每日 ZIP 备份。跨机使用请另行创建密码备份。导出操作仍可能产生明文。',
    '选择位置并创建',
  )
}

async function handleEncryptLibrary(): Promise<void> {
  if (!isReady.value || fileTransferBusy.value || libraryActionBusy.value || libraryWriteBusy.value) {
    return
  }
  if (libraryEncrypted.value) {
    setFeedback('当前资料库已加密，不能重复创建加密副本。', 'error')
    return
  }
  if (!(await confirmEncryptLibrary())) {
    setFeedback('已取消创建加密资料库副本。')
    return
  }

  encryptLibraryBusy.value = true
  setFeedback('正在创建加密资料库副本…')
  try {
    const result = await encryptWorkspaceLibrary()
    if (result === null) {
      setFeedback('已取消创建加密资料库副本。')
      return
    }
    const counts = `${result.entries} 条条目，${result.originals} 个原件`
    setFeedback(`已创建加密资料库副本（${counts}）：${result.path}`, 'success')
    const openEncrypted = await askConfirmation(
      '加密资料库副本已创建',
      `加密副本已创建到：${result.path}\n\n原资料库仍保持明文。选择「打开加密资料库」将切换到新资料库，` +
        '未保存的修改会按提示处理；选择「取消」则留在当前资料库。',
      '打开加密资料库',
    )
    if (openEncrypted) {
      await switchLibrary(true, '加密资料库')
    }
  } catch (error) {
    setFeedback(encryptLibraryError(error), 'error')
  } finally {
    encryptLibraryBusy.value = false
  }
}

async function handleOpenLibrary(): Promise<void> {
  await switchLibrary(false)
}

watch(status, (next) => {
  if (next === 'ready') {
    if (libraryActionBusy.value) {
      return
    }
    void loadInitialLibrary()
  } else if (next !== 'starting' && preparingRecovery.value) {
    void prepareDraftRecovery()
  }
})

watch([
  () => draft.value ? snapshotDraft(draft.value) : null,
  isDirty, hasConflict,
], () => {
  scheduleDraftRecovery()
  scheduleAutoSave()
})

watch(editorDocumentKey, () => {
  editorMode.value = draft.value?.kind === 'memory' ? 'source' : 'rich'
  propertiesOpen.value = false
  void nextTick(() => {
    if (documentScroll.value) {
      documentScroll.value.scrollTop = 0
    }
  })
})

onMounted(() => {
  window.addEventListener('keydown', handleWindowKeydown)
  window.addEventListener('contextmenu', handleWindowContextMenu, true)
  document.addEventListener('visibilitychange', flushDraftWhenHidden)
  compactQuery.addEventListener('change', updateCompactMode)
  void pollStatus()
})

onBeforeUnmount(() => {
  cancelAutoSave()
  flushDraftRecovery()
  disposed = true
  window.removeEventListener('keydown', handleWindowKeydown)
  window.removeEventListener('contextmenu', handleWindowContextMenu, true)
  document.removeEventListener('visibilitychange', flushDraftWhenHidden)
  compactQuery.removeEventListener('change', updateCompactMode)
  if (timer !== undefined) {
    clearTimeout(timer)
    timer = undefined
  }
  if (feedbackTimer !== undefined) {
    window.clearTimeout(feedbackTimer)
    feedbackTimer = undefined
  }
})
</script>

<template>
  <div class="app-shell" :class="{ 'App--home': activePage === 'home', 'App--journal': activePage === 'journal', 'App--knowledge': activePage === 'knowledge' }">
    <DesktopTopBar
      ref="topBar"
      :active="activePage"
      :counts="{
        journal: entryStats.journal,
        knowledge: entryStats.note,
        archivedJournal: entryStats.archivedJournal,
        archivedNote: entryStats.archivedNote,
      }"
      :quick-items="quickEntryCommands"
      :disabled="preparingRecovery || libraryActionBusy || backupBusy || encryptLibraryBusy || importDialogOpen"
      :search-disabled="!isReady"
      :list-toggle="compact && !homeOpen && !management"
      :list-open="navigationOpen"
      @home="navigate('home')"
      @journal="navigate('journal')"
      @knowledge="navigate('knowledge')"
      @open-search="openGlobalSearchEntry"
      @search-all="searchAllFromBar"
      @ask="askFromBar"
      @quick="topQuick"
      @settings="navigate('settings')"
      @list="toggleNavigation"
    />
    <ManagementPage v-if="management" :key="management" :page="management" :commands="fileCommands"
      :inert="railOpen || libraryActionBusy || backupBusy || encryptLibraryBusy || importDialogOpen" @run="runFileCommand" />
    <div
      v-show="!management"
      class="workspace"
      :class="{
        'workspace--collapsed': !compact && listHidden,
        'workspace--journal': !homeOpen && activePage === 'journal',
        'workspace--knowledge': !homeOpen && activePage === 'knowledge',
        'workspace--knowledge-empty': knowledgeEmpty,
      }"
      :inert="!!workspacePage || railOpen || libraryActionBusy || backupBusy || encryptLibraryBusy || preparingRecovery || importDialogOpen"
    >
      <button
        v-if="compact && navigationOpen"
        class="navigation-scrim"
        type="button"
        tabindex="-1"
        aria-label="关闭条目列表"
        @click="closeNavigation"
      ></button>

      <KnowledgeCollections
        v-if="!homeOpen && view === 'active' && activePage === 'knowledge'"
        :entries="knowledgeEntries"
        :organization="organization"
        :folders="orderedKnowledgeFolders"
        :assignments="knowledgeOrganization.assignments"
        :inbox-id="knowledgeOrganization.inbox_id"
        :active-folder="activeFolder"
        :organization-view="organizationView"
        :ready="isReady"
        :busy="libraryWriteBusy || fileTransferBusy"
        :pending-organization="automaticPendingCount"
        :trash-count="trashedEntries.length"
        :sources="knowledgeSources"
        :active-source="activeKnowledgeSource"
        @folder="activeFolder = $event"
        @create-folder="createFolder"
        @rename-folder="renameFolder"
        @move-folder="moveFolder"
        @delete-folder="deleteFolder"
        @organization="organizationView = $event"
        @add-material="openAddMaterial"
        @new-note="requestNewEntry('note')"
        @organize="openOrganization"
        @auto-organize="openAutomaticOrganization"
        @trash="switchView('trash')"
        @ask="openAssistant('knowledge')"
        @tag="filterKnowledgeByTag"
        @source="activeKnowledgeSource = $event"
        @sources="folderWatchOpen = true"
      />

      <aside
        v-show="!knowledgeEmpty"
        id="library"
        ref="sidebar"
        class="library"
        :class="{ 'library--open': navigationOpen }"
        aria-label="条目列表"
        @keydown="handleLibraryKeys"
      >
        <div class="library-heading">
          <div
            v-if="view === 'active' && activePage === 'journal'"
            class="journal-space-tabs"
            role="tablist"
            aria-label="日记空间视图"
          >
            <button
              type="button"
              role="tab"
              :aria-selected="journalSubView === 'journal'"
              @click="closeRevisit()"
            >日记</button>
            <button
              type="button"
              role="tab"
              :aria-selected="journalSubView === 'revisit'"
              @click="openRevisit(revisitInitialTab, $event)"
            >回望</button>
          </div>
          <h1 v-else>{{ view === 'trash' ? '回收站' : kindFilter === 'all' ? '资料库' : pageLabels[kindFilter] }}</h1>
          <button
            v-if="view === 'trash'"
            type="button"
            class="command-button"
            @click="switchView('active')"
          >
            返回资料库
          </button>
          <button
            v-else
            type="button"
            class="command-button library-add"
            :title="kindFilter === 'journal' ? `写一篇 ${journalSelectedDate || localToday()} 的日记` : kindFilter === 'memory' ? '新建记忆' : '新建笔记'"
            @click="requestNewEntry(kindFilter === 'all' ? 'note' : kindFilter, kindFilter === 'journal' ? (journalSelectedDate || localToday()) : undefined)"
          >
            <span class="symbol" aria-hidden="true">&#xE710;</span>
          </button>
        </div>

        <JournalCalendar
          v-if="view === 'active' && kindFilter === 'journal' && !showingSearch"
          inline
          :today="localToday()"
          :active-date="journalSelectedDate || selectedEmptyDate || draft?.eventDate"
          :entries="activeEntries"
          @select-date="selectCalendarDate"
          @open-entry="selectEntry"
          @write-journal="writeCalendarJournal"
        />
        <div v-if="view === 'active' && kindFilter === 'memory'" class="section-actions">
          <button type="button" class="button" :disabled="!isReady" @click="navigate('review')">待审核记忆</button>
          <button type="button" class="button" @click="requestNewEntry('memory')">新建记忆</button>
        </div>
        <div v-if="view === 'active' && !homeOpen" class="section-actions shelf-controls">
          <template v-if="activePage === 'journal' && !showingSearch">
            <button
              type="button"
              class="command-button journal-new-day-btn"
              @click="requestNewEntry('journal', journalSelectedDate || localToday())"
            >
              <NavIcon name="plus" />写新日记
            </button>
            <button
              v-if="journalSelectedDate"
              type="button"
              class="command-button"
              @click="journalSelectedDate = null"
            >全部日期</button>
            <button
              v-else
              type="button"
              class="command-button"
              @click="selectCalendarDate(localToday())"
            >只看今天</button>
          </template>
          <button
            class="command-button"
            :class="{ 'search-filter-toggle--active': hasSearchFilters || Boolean(searchText) }"
            type="button"
            :aria-expanded="browsingFilters"
            @click="browsingFilters = !browsingFilters; searchFiltersOpen = browsingFilters"
          >
            <NavIcon name="search" />筛选
          </button>
        </div>
        <div v-show="browsingFilters || homeOpen" v-if="view === 'active'" class="library-search">
          <form class="search-box" role="search" aria-label="搜索资料库" @submit.prevent="runSearch()">
            <span class="symbol search-icon" aria-hidden="true">&#xE721;</span>
            <input
              ref="searchInput"
              v-model="searchText"
              type="search"
              maxlength="256"
              autocomplete="off"
              placeholder="按关键词过滤列表"
              aria-label="按关键词过滤列表"
              aria-keyshortcuts="Ctrl+F"
              @keydown="handleSearchKeys"
            />
            <button v-if="searchText" type="button" class="search-clear" title="清除搜索词" aria-label="清除搜索词" @click="clearSearchText">
              <span class="symbol" aria-hidden="true">&#xE711;</span>
            </button>
          </form>
        </div>

        <p
          v-if="view === 'active' && searchSemantic"
          class="library-message"
          role="status"
          style="padding: 2px 14px 6px; font-size: 12px"
        >
          语义检索仅在本机运行，比较标题和正文开头，按相似度最多显示 50 条。
        </p>

        <div v-if="view === 'active' && (browsingFilters || homeOpen)" class="library-organization">
          <select v-if="activePage === 'knowledge'" v-model="organizationView" aria-label="整理状态">
            <option value="active">未归档</option>
            <option value="favorite">收藏</option>
            <option value="archived">已归档</option>
          </select>
          <select v-if="kindFilter === 'memory'" v-model="memoryTypeFilter" aria-label="筛选记忆类型">
            <option value="">全部记忆类型</option>
            <option v-for="(label, value) in memoryTypeLabels" :key="value" :value="value">{{ label }}</option>
          </select>
          <select v-if="activePage === 'knowledge'" v-model="activeFolder" aria-label="资料文件夹">
            <option value="">全部资料文件夹</option>
            <option v-for="folder in orderedKnowledgeFolders" :key="folder.id" :value="folder.id">
              {{ '　'.repeat(folder.depth) }}{{ folder.name }}
            </option>
          </select>
        </div>

        <div class="library-rows" :aria-busy="showingSearch ? searchBusy : listLoading">
          <div v-if="view === 'active' && searchFiltersOpen && (browsingFilters || homeOpen)" id="search-filters" class="search-filters">
            <label for="search-date-from">日期起</label>
            <input id="search-date-from" v-model="searchDateFrom" type="date" />
            <label for="search-date-to">日期止</label>
            <input id="search-date-to" v-model="searchDateTo" type="date" />
            <template v-if="activePage !== 'journal'">
              <label for="search-tag">标签</label>
              <input id="search-tag" v-model="searchTag" type="text" maxlength="64" autocomplete="off" />
              <label for="search-related">包含关联资料</label>
              <input id="search-related" v-model="searchRelated" type="checkbox" style="width: 16px; min-height: 16px; margin: 0" />
              <label for="search-semantic">本地语义检索</label>
              <input id="search-semantic" v-model="searchSemantic" type="checkbox" style="width: 16px; min-height: 16px; margin: 0" />
            </template>
            <button v-if="hasSearchFilters" type="button" class="command-button search-reset" @click="resetSearchFilters">清除筛选</button>
          </div>
          <template v-if="showingSearch">
            <div v-if="searchError" class="library-message" role="alert">
              <p>
                {{
                  searchError === 'date-range'
                    ? '开始日期不能晚于结束日期。'
                    : searchError === 'semantic'
                      ? '语义检索失败，请重试或改用关键词。'
                      : '检索失败，请重试。'
                }}
              </p>
              <button
                v-if="searchError === 'query' || searchError === 'semantic'"
                type="button"
                class="button"
                @click="searchNextOffset === null ? runSearch() : nextSearchPage()"
              >重试</button>
              <button v-if="searchError === 'semantic'" type="button" class="button" @click="searchSemantic = false">改用关键词</button>
            </div>
            <p v-else-if="!isReady" class="library-message">{{ message }}</p>
            <p v-else-if="searchIndexing" class="library-message" role="status">
              正在本机建立语义索引… {{ searchIndexing.done }} / {{ searchIndexing.total }}
            </p>
            <p v-else-if="searchBusy && !filteredEntries.length" class="library-message" role="status">正在检索…</p>
            <p v-else-if="!filteredEntries.length" class="library-message" role="status">没有找到条目。可换个关键词或调整筛选。</p>
          </template>
          <div v-else-if="listError" class="library-message" role="alert">
            <p>{{ listError }}</p>
            <button type="button" class="button" :disabled="!isReady || listLoading" @click="refreshLists">
              重试
            </button>
          </div>
          <p v-else-if="listLoading && !filteredEntries.length" class="library-message">正在载入…</p>
          <p v-else-if="!isReady && !filteredEntries.length" class="library-message">{{ message }}</p>
          <p v-else-if="!filteredEntries.length" class="library-message">
            {{ view === 'trash' ? '废纸篓为空' : kindFilter === 'all' ? '暂无条目' : '此类型暂无条目' }}
          </p>

          <section
            v-for="group in entryListGroups"
            :key="group.id"
            class="entry-list-group"
            :data-journal-date="view === 'active' && activePage === 'journal' ? group.id : undefined"
          >
            <header v-if="view === 'trash'" class="entry-list-group__head">
              <h2 class="entry-list-group__title">{{ group.label }} · {{ group.entries.length }}</h2>
              <div class="entry-list-group__actions">
                <button
                  type="button"
                  :disabled="Boolean(trashGroupBusy) || !isReady"
                  @click="restoreTrashGroup(group)"
                >全部恢复</button>
                <button
                  type="button"
                  class="entry-list-group__danger"
                  :disabled="Boolean(trashGroupBusy) || !isReady"
                  @click="purgeTrashGroup(group)"
                >永久删除</button>
              </div>
            </header>
            <header
              v-else-if="view === 'active' && activePage === 'journal' && group.label"
              class="journal-date-group__head"
            >
              <span>{{ group.label }}</span>
              <small>{{ group.entries.length }} 篇</small>
            </header>
            <p
              v-if="view === 'active' && activePage === 'journal' && !showingSearch && !group.entries.length"
              class="library-message journal-day-empty"
            >
              这天还没有日记。
            </p>
            <ul v-else class="entry-list">
            <li
              v-for="entry in group.entries"
              :key="entry.id"
              class="entry-row"
              @contextmenu="openEntryContextMenu($event, entry)"
            >
              <button
                type="button"
                class="entry-open"
                :class="{ 'entry-open--journal': view === 'active' && activePage === 'journal' }"
                :aria-current="selectedId === entry.id ? 'true' : undefined"
                :aria-haspopup="entryMenuAvailable(entry) ? 'menu' : undefined"
                :aria-keyshortcuts="entryMenuAvailable(entry) ? 'Shift+F10' : undefined"
                :disabled="!isReady"
                :title="entry.title"
                @click="view === 'active' ? selectEntry(entry) : selectTrashedEntry(entry)"
                @keydown="handleEntryMenuKeydown($event, entry)"
              >
                <span v-if="!(view === 'active' && activePage === 'journal')" class="entry-glyph" :class="entry.kind">
                  <img
                    v-if="entry.material?.type === 'image' && entry.material.state !== 'missing'"
                    :src="materialContentUrl(entry.id)"
                    alt=""
                    loading="lazy"
                  />
                  <NavIcon v-else :name="entry.kind" />
                </span>
                <span class="entry-text">
                  <span class="entry-title-row">
                    <span class="entry-title">{{ entryDisplayTitle(entry) }}</span>
                    <span v-if="entry.private" class="entry-private">
                      <span class="symbol" aria-hidden="true">&#xE72E;</span>
                      <span class="visually-hidden">私密</span>
                    </span>
                  </span>
                  <template v-if="view === 'active' && activePage === 'journal'">
                    <span v-if="entry.snippet || entry.excerpt" class="entry-excerpt">{{ entry.snippet || entry.excerpt }}</span>
                    <span v-if="entry.word_count || (searchText && entry.recall_reason && (searchRelated || searchSemantic))" class="entry-detail">
                      <span v-if="entry.word_count">{{ entry.word_count }} 字</span>
                      <span v-if="searchText && entry.recall_reason && (searchRelated || searchSemantic)" class="entry-recall">{{ entry.recall_reason === 'source' && entry.kind === 'memory' ? '原文命中' : recallReasonLabels[entry.recall_reason] }}</span>
                    </span>
                  </template>
                  <template v-else>
                    <span class="entry-detail">
                      <span>{{ entry.material ? materialTypeLabels[entry.material.type] : entry.memory_type ? memoryTypeLabels[entry.memory_type] + '记忆' : entryKindLabels[entry.kind] }}</span>
                      <span v-if="entry.annotation" class="entry-annotation">{{ entry.annotation }}</span>
                      <span v-if="view === 'trash' && entry.deleted_at">删除于 {{ formatLocalDate(entry.deleted_at) }}</span>
                      <span v-if="entry.material?.storage === 'linked'">{{ entry.material.state === 'missing' ? '原件失效' : '外部文件' }}</span>
                      <span v-if="searchText && entry.recall_reason && (searchRelated || searchSemantic)" class="entry-recall">{{ entry.recall_reason === 'source' && entry.kind === 'memory' ? '原文命中' : recallReasonLabels[entry.recall_reason] }}</span>
                      <span>{{ entry.event_date || formatLocalDate(entry.created_at) }}</span>
                    </span>
                    <span v-if="entry.snippet" class="entry-snippet">{{ entry.snippet }}</span>
                  </template>
                </span>
              </button>
            </li>
            </ul>
          </section>
          <button
            v-if="showingSearch && searchNextOffset !== null && !searchError"
            type="button"
            class="command-button search-more"
            :disabled="searchBusy"
            @click="nextSearchPage"
          >
            {{ searchBusy ? '正在加载…' : '加载更多' }}
          </button>
        </div>

        <footer class="library-footer">
          <button v-if="view === 'active' && activePage === 'knowledge'" class="command-button" type="button" :disabled="tools[1].disabled" @click="navigate('organize')">
            <NavIcon name="auto" />批量整理
          </button>
          <button v-else-if="view === 'active'" class="command-button" type="button" :disabled="!isReady" @click="navigate('trash')">
            <NavIcon name="trash" />回收站<template v-if="trashedEntries.length"> {{ trashedEntries.length }}</template>
          </button>
          <span v-if="showingSearch" class="library-count" role="status">
            <template v-if="!searchBusy && !searchError && isReady">
              {{ searchNextOffset === null ? `${filteredEntries.length} 项结果` : `已显示 ${filteredEntries.length} 项` }}
            </template>
          </span>
          <span v-else class="library-count">{{ filteredEntries.length }} 项</span>
        </footer>
      </aside>

      <main class="reading-area" :inert="compact && navigationOpen">
        <WorkspaceHome
          ref="home"
          v-if="homeOpen"
          :entries="recentEntries"
          :archived="{ journal: entryStats.archivedJournal, note: entryStats.archivedNote }"
          :resume-entry="resumeEntry"
          :draft-today="journalDraftToday"
          :ready="isReady"
          :loading="listLoading"
          :error="listError"
          @open-entry="selectEntry"
          :can-import="isReady && !fileTransferBusy"
          @import="navigate('import')"
          @timeline="openRevisit('time')"
          @review="openRevisit('review')"
          @relations="openRevisit('relations')"
          @ask="openAssistant('knowledge')"
          @organize="openOrganization"
          @auto-organize="openAutomaticOrganization"
          @new-journal="requestNewEntry('journal')"
          @primary-journal="resumeJournal"
          @new-note="requestNewEntry('note')"
          @retry="refreshLists"
        >
          <ReviewReports v-if="!standaloneReport" ref="reports" :entries="recentEntries" :ready="isReady" @open-entry="selectEntry" />
        </WorkspaceHome>
        <RevisitWorkspace
          v-else-if="view === 'active' && activePage === 'journal' && journalSubView === 'revisit'"
          inline
          :entries="activeEntries"
          :ready="isReady"
          :current-entry="currentEntrySummary"
          :initial-tab="revisitInitialTab"
          @close="closeRevisit"
          @open-entry="openEntryFromRevisit"
          @memory-review="openMemoryReviewFromRevisit"
          @timeline="openTimelineFromRevisit"
          @graph="openGraphFromRevisit"
          @reports="openReportsFromRevisit"
          @new-memory="newMemoryFromRevisit"
        />
        <div v-else-if="entryLoading" class="pane-message" role="status" aria-busy="true">
          正在打开条目…
        </div>
        <div v-else-if="editorError" class="pane-message" role="alert">
          <p>{{ editorError }}</p>
          <button type="button" class="button" :disabled="!isReady" @click="view === 'active' ? retryActiveEntry() : retryTrashedEntry()">
            重试
          </button>
        </div>
        <div
          v-else-if="view === 'active' && activePage === 'journal' && selectedEmptyDate && !draft"
          class="pane-message pane-message--empty journal-empty-date"
        >
          <p class="journal-empty-date__day">{{ selectedEmptyDate }}</p>
          <h2>这天还没有写日记</h2>
          <p>可以在这里补写这天的记录，或从左侧日历选择其他日期。</p>
          <button type="button" class="button button--primary" @click="requestNewEntry('journal', selectedEmptyDate)">
            补写这天的日记
          </button>
        </div>

        <template v-else-if="draft && view === 'active'">
          <div v-if="conflictMessage" class="document-warning" role="alert">
            <span>{{ conflictMessage }}</span>
            <button type="button" class="button" :disabled="!isReady" @click="reloadAfterConflict">重新加载</button>
          </div>

          <div class="document-main" :class="{ 'document-main--with-context': activePage === 'journal' && journalContextOpen && !propertiesOpen }">
            <aside v-if="propertiesOpen" id="entry-properties" class="properties" aria-labelledby="properties-heading">
              <header class="properties-heading">
                <h2 id="properties-heading">条目属性</h2>
                <button type="button" class="command-button close-button" aria-label="关闭属性" title="关闭属性" @click="closeProperties">
                  <span class="symbol" aria-hidden="true">&#xE711;</span>
                </button>
              </header>

              <div class="property-field">
                <template v-if="isMaterialEntry">
                  <span class="property-label">类型</span>
                  <span class="property-value">{{ currentMaterial ? materialTypeLabels[currentMaterial.type] : '资料' }}</span>
                </template>
                <template v-else>
                  <label for="entry-kind">类型</label>
                  <select id="entry-kind" v-model="draft.kind" disabled>
                    <option value="note">笔记</option>
                    <option value="journal">日记</option>
                    <option v-if="draft.kind === 'memory'" value="memory">记忆</option>
                  </select>
                </template>
              </div>
              <div class="property-field">
                <label for="entry-event-date">事件日期</label>
                <input id="entry-event-date" ref="dateInput" v-model="draft.eventDate" type="date" />
              </div>
              <div v-if="draft.kind === 'note'" class="property-field">
                <label for="entry-folder">资料文件夹</label>
                <select
                  v-if="draft.id"
                  id="entry-folder"
                  :value="knowledgeOrganization.assignments[draft.id] || knowledgeOrganization.inbox_id"
                  :disabled="organizationBusy || !isReady"
                  @change="moveCurrentToFolder"
                >
                  <option v-for="folder in orderedKnowledgeFolders" :key="folder.id" :value="folder.id">
                    {{ '　'.repeat(folder.depth) }}{{ folder.name }}
                  </option>
                </select>
                <p v-else class="property-note">保存后放入当前选中的资料文件夹；未选择时进入收集箱。</p>
              </div>
              <div class="property-field">
                <label for="entry-tags">标签</label>
                <input id="entry-tags" v-model="draft.tagsText" type="text" autocomplete="off" placeholder="用逗号分隔" />
              </div>
              <div v-if="draft.kind === 'note'" class="property-field">
                <label for="entry-annotation">我的说明</label>
                <textarea
                  id="entry-annotation"
                  v-model="draft.annotation"
                  rows="4"
                  maxlength="20000"
                  placeholder="这份资料的用途、判断或提醒"
                  :disabled="!isReady || saving"
                ></textarea>
                <p class="property-note">独立保存，不覆盖原件和提取正文；本地搜索可以命中，默认不随 AI 请求发送。</p>
              </div>
              <label v-if="draft.kind === 'memory'" class="private-field" for="entry-private">
                <input id="entry-private" v-model="draft.private" type="checkbox" :disabled="draft.kind === 'memory' && baseline?.private" />
                {{ privacyLabels[draft.privacyLevel === 'normal' ? 'local_only' : draft.privacyLevel] }}
              </label>
              <div v-else class="property-field">
                <label for="entry-privacy-level">隐私等级</label>
                <select
                  id="entry-privacy-level"
                  v-model="draft.privacyLevel"
                  :aria-describedby="privacyFloorLabel ? 'entry-privacy-floor' : undefined"
                  @change="draft.private = draft.privacyLevel !== 'normal'"
                >
                  <option
                    v-for="option in privacyOptions"
                    :key="option.level"
                    :value="option.level"
                    :disabled="option.disabled"
                  >{{ option.label }}</option>
                </select>
                <p v-if="privacyFloorLabel" id="entry-privacy-floor" class="privacy-floor-hint" role="note">
                  此笔记由问答或对话派生并关联来源，最低隐私等级为「{{ privacyFloorLabel }}」，不能选择更低级别。
                </p>
              </div>
              <template v-if="draft.kind === 'memory'">
                <div class="property-field">
                  <label for="memory-type">记忆类型</label>
                  <select id="memory-type" v-model="draft.memoryType">
                    <option value="" disabled>{{ draft.id ? '未标注类型' : '选择记忆类型' }}</option>
                    <option v-for="(label, value) in memoryTypeLabels" :key="value" :value="value">{{ label }}</option>
                  </select>
                </div>
                <div class="property-field memory-nature-field">
                  <label for="memory-nature">信息性质</label>
                  <select id="memory-nature" v-model="draft.nature">
                    <option value="" disabled>选择信息性质</option>
                    <option v-for="(label, value) in memoryNatureLabels" :key="value" :value="value">{{ label }}</option>
                  </select>
                </div>
                <button v-if="draft.id" type="button" class="button" :disabled="!isReady || saving || memoryBusy" @click="toggleMemoryLock">
                  {{ draft.locked ? '解除锁定' : '锁定记忆' }}
                </button>
              </template>
            </aside>

            <div ref="documentScroll" class="document-scroll" :inert="compact && propertiesOpen">
              <DocumentEditorSheet
                ref="editorSheet"
                :document-key="editorDocumentKey"
                :draft="draft"
                :editor-mode="editorMode"
                :is-material-entry="isMaterialEntry"
                :current-material="currentMaterial"
                :material-text="materialText"
                :material-text-visible="materialTextVisible"
                :current-folder-path="currentFolderPath"
                :save-state-text="saveStateText"
                :save-state-tone="saveStateTone"
                :properties-open="propertiesOpen"
                :show-context-toggle="activePage === 'journal'"
                :context-open="journalContextOpen"
                :context-count="journalContextCount"
                :privacy-floor-label="privacyFloorLabel"
                :is-ready="isReady"
                :busy="fileTransferBusy || libraryWriteBusy"
                :content-commands="contentCommands"
                :more-commands="moreCommands"
                :entry-kind-labels="entryKindLabels"
                :material-type-labels="materialTypeLabels"
                :memory-type-labels="memoryTypeLabels"
                :memory-nature-labels="memoryNatureLabels"
                :privacy-labels="privacyLabels"
                :autofocus-body="autofocusBody"
                :is-today-blank="isTodayBlankJournal"
                :recent-journals="recentJournalsForBlank"
                @save="saveDraft()"
                @update:title="draft.title = $event"
                @update:body="draft.body = $event"
                @update:tags-text="draft.tagsText = $event"
                @update:material-text-visible="materialTextVisible = $event"
                @update:editor-mode="editorMode = $event"
                @open-properties="openProperties($event)"
                @toggle-properties="toggleProperties"
                @toggle-context="toggleJournalContext"
                @ask-current="openAssistant('current')"
                @content-command="runContentCommand"
                @more-command="runMoreCommand"
                @import-material="importMaterialCopy"
                @open-recent-journal="selectEntry"
              >
                <template #above-editor>
                  <section
                    v-if="draft.kind === 'note' && draft.sourceReferences.length"
                    class="entry-sources"
                    aria-labelledby="entry-sources-heading"
                  >
                    <header class="entry-sources__heading">
                      <h2 id="entry-sources-heading">来源</h2>
                      <span>转存问答或对话时保留的资料片段</span>
                    </header>
                    <ul class="entry-sources__list">
                      <li
                        v-for="(source, index) in draft.sourceReferences"
                        :key="`${source.entry_id}-${source.version ?? 'legacy'}-${index}`"
                        class="entry-source"
                      >
                        <div class="entry-source__meta">
                          <span v-if="source.recorded_at">{{ formatLocalDate(source.recorded_at) }}</span>
                          <span v-if="source.version !== null">第 {{ source.version }} 版</span>
                          <span class="entry-source__status" :class="`entry-source__status--${source.status}`">
                            {{ sourceStatusLabels[source.status] }}
                          </span>
                        </div>
                        <button
                          v-if="sourceCanOpen(source)"
                          type="button"
                          class="entry-source__title"
                          @click="openQuestionSource(source)"
                        >{{ source.title }}</button>
                        <span v-else class="entry-source__title">{{ source.title }}</span>
                        <p v-if="source.excerpt" class="entry-source__excerpt">
                          <span v-if="source.status === 'changed'" class="entry-source__excerpt-label">保存时片段：</span>
                          {{ source.excerpt }}
                        </p>
                        <p v-if="source.status === 'changed'" class="entry-source__hint">原文已更新，请打开现行原文核对。</p>
                        <p v-else-if="source.status === 'unavailable'" class="entry-source__hint">来源已移至废纸篓，旧片段仍保留在此。</p>
                        <p v-else-if="source.status === 'forgotten'" class="entry-source__hint">来源片段已遗忘，不再显示内容。</p>
                        <p v-else-if="source.status === 'legacy'" class="entry-source__hint">旧版转存仅记录来源条目，不包含版本和片段。</p>
                      </li>
                    </ul>
                  </section>
                  <MemorySources
                    v-if="draft.kind === 'memory'"
                    :key="editorDocumentKey"
                    ref="memorySourcesEditor"
                    v-model="draft.sources"
                    :entries="activeEntries"
                    :disabled="saving || memoryBusy"
                    @open-source="openMemorySource"
                  />
                </template>

                <template #below-editor>
                  <section
                    v-if="activePage === 'knowledge' && currentOrganizationResult?.result"
                    class="entry-organization-suggestion"
                    aria-labelledby="organization-suggestion-title"
                  >
                    <header>
                      <div>
                        <h2 id="organization-suggestion-title">资料整理建议</h2>
                      </div>
                      <span>第 {{ currentOrganizationResult.source_version }} 版</span>
                    </header>
                    <p>{{ currentOrganizationResult.result.summary }}</p>
                    <div class="entry-organization-suggestion__meta">
                      <span v-if="currentOrganizationResult.result.category">建议资料文件夹 · {{ currentOrganizationResult.result.category }}</span>
                      <span v-for="tag in currentOrganizationResult.result.tags.slice(0, 6)" :key="tag"># {{ tag }}</span>
                    </div>
                    <p v-if="currentOrganizationResult.current_version !== currentOrganizationResult.source_version" class="entry-organization-suggestion__warning">
                      原文已有更新，请核对后再决定是否采用这条建议。
                    </p>
                    <button type="button" @click="openAutomaticOrganization">查看并审核整理结果</button>
                  </section>
                  <section
                    v-if="draft.kind === 'note' && draft.knowledgeCopy"
                    class="knowledge-copy-source"
                    aria-labelledby="knowledge-copy-source-title"
                  >
                    <div>
                      <h2 id="knowledge-copy-source-title">来自日记「{{ draft.knowledgeCopy.source_title || '无题' }}」</h2>
                      <p>
                        这是独立快照，日记原文未被移动。副本标签和资料文件夹独立管理。
                      </p>
                    </div>
                    <div class="knowledge-copy-source__actions">
                      <span class="knowledge-copy-source__status" :class="`is-${draft.knowledgeCopy.status}`">
                        {{
                          draft.knowledgeCopy.status === 'changed'
                            ? `来源已更新到第 ${draft.knowledgeCopy.current_version} 版`
                            : draft.knowledgeCopy.status === 'unavailable'
                              ? '来源日记暂不可用'
                              : '与来源版本一致'
                        }}
                      </span>
                      <button
                        type="button"
                        class="command-button"
                        :disabled="draft.knowledgeCopy.status === 'unavailable'"
                        @click="openQuestionSource({ entry_id: draft.knowledgeCopy.source_entry_id, version: draft.knowledgeCopy.source_version })"
                      >查看来源</button>
                      <button
                        v-if="draft.knowledgeCopy.status === 'changed'"
                        type="button"
                        class="button"
                        :disabled="saving || isDirty || !isReady"
                        @click="refreshCurrentKnowledgeCopy"
                      >更新副本…</button>
                    </div>
                  </section>
                  <EntryAttachments
                    v-if="draft.id && draft.kind !== 'memory' && !isMaterialEntry"
                    :key="draft.id"
                    ref="entryAttachments"
                    :entry-id="draft.id"
                    :ready="isReady"
                    @busy="attachmentBusy = $event"
                    @append="draft.body += $event"
                    @confirm-remove="removeEntryAttachment"
                  />
                </template>
              </DocumentEditorSheet>
            </div>

            <aside v-if="activePage === 'journal' && journalContextOpen && !propertiesOpen" class="journal-context" aria-label="当前记录的关联内容">
              <header class="journal-context__heading">
                <div><h2>与这篇有关</h2></div>
                <button type="button" aria-label="关闭关联面板" @click="journalContextOpen = false">收起</button>
              </header>

              <section class="journal-context__card">
                <h3>{{ draft.kind === 'memory' ? '这段记忆从原文中来' : '继续问这篇记录' }}</h3>
                <p>{{ draft.tagsText ? `当前标签：${draft.tagsText}` : '还没有标签。添加标签后，相关记录会在这里更容易被找到。' }}</p>
                <button type="button" @click="openAssistant('current')">问问知迹</button>
              </section>

              <section v-if="draft.knowledgeCopies.length" class="journal-context__related" aria-labelledby="journal-copies-title">
                <header><h3 id="journal-copies-title">知识库副本</h3><span>{{ draft.knowledgeCopies.length }} 条</span></header>
                <ul>
                  <li v-for="copy in draft.knowledgeCopies" :key="copy.entry_id">
                    <button type="button" :disabled="copy.status === 'unavailable'" @click="openRelatedEntry(copy.entry_id)">
                      <NavIcon name="note" />
                      <span>
                        <strong>{{ copy.title || '无题资料' }}</strong>
                        <small>{{ copy.status === 'unavailable' ? '副本已在回收站' : `副本第 ${copy.version} 版 · 来源第 ${copy.source_version} 版` }}</small>
                      </span>
                    </button>
                  </li>
                </ul>
              </section>

              <button v-if="memoryPendingCount" type="button" class="journal-context__pending" @click="navigate('review')">
                <span>待确认记忆</span>
                <strong>{{ memoryPendingCount }}</strong>
                <small>查看原文与来源</small>
              </button>

              <section class="journal-context__related" aria-labelledby="journal-related-title">
                <header><h3 id="journal-related-title">相关记录</h3><span>{{ journalRelatedEntries.length }} 条</span></header>
                <ul v-if="journalRelatedEntries.length">
                  <li v-for="entry in journalRelatedEntries" :key="entry.id">
                    <button type="button" @click="selectEntry(entry)">
                      <NavIcon :name="entry.kind" />
                      <span><strong>{{ entryDisplayTitle(entry) }}</strong><small>{{ entryTypeLabel(entry) }} · {{ formatLocalDate(entry.updated_at) }}</small></span>
                    </button>
                  </li>
                </ul>
                <p v-else>还没有共同标签的相关记录。</p>
              </section>

              <svg class="journal-context__ornament" viewBox="0 0 220 82" aria-hidden="true">
                <circle cx="176" cy="18" r="8"></circle>
                <path d="M8 58c28-15 53-16 73-2 19 13 43 11 68-1 20-10 40-12 63-4"></path>
                <path d="M14 69c31-9 61-8 89 0s54 8 105-2"></path>
              </svg>
            </aside>
          </div>
        </template>

        <template v-else-if="trashedEntry && view === 'trash'">
          <div class="document-toolbar">
            <span class="trash-context">废纸篓 · 只读</span>
            <div class="document-actions">
              <button type="button" class="command-button" :disabled="!isReady" @click="showEntryHistory(trashedEntry)">历史</button>
              <button v-if="trashedEntry.kind === 'memory'" type="button" class="command-button" :disabled="!canRestoreSelected || memoryBusy" @click="forgetSelectedMemory(trashedEntry)">遗忘…</button>
              <button type="button" class="button button--primary" :disabled="!canRestoreSelected || memoryBusy" @click="restoreSelectedTrash">
                恢复此条目
              </button>
            </div>
          </div>
          <div class="document-scroll">
            <article class="document-sheet" aria-labelledby="trash-heading">
              <h2 id="trash-heading" ref="trashTitle" class="document-title" tabindex="-1">{{ entryDisplayTitle(trashedEntry) }}</h2>
              <div class="document-meta">
                <span>{{ entryTypeLabel(trashedEntry) }}</span>
                <span v-if="trashedEntry.event_date">{{ trashedEntry.event_date }}</span>
                <span v-if="trashedEntry.deleted_at">删除于 {{ formatLocalDate(trashedEntry.deleted_at) }}</span>
                <span v-if="trashedEntry.private">私密</span>
              </div>
              <dl v-if="trashedEntry.category || trashedEntry.tags.length" class="trash-details">
                <template v-if="trashedEntry.category">
                  <dt>分类</dt><dd>{{ trashedEntry.category }}</dd>
                </template>
                <template v-if="trashedEntry.tags.length">
                  <dt>标签</dt><dd>{{ trashedEntry.tags.join('、') }}</dd>
                </template>
              </dl>
              <MaterialViewer
                v-if="trashedEntry.material"
                :material="trashedEntry.material"
                :title="trashedEntry.title"
                :extracted-text="trashedEntry.body"
                read-only
              />
              <pre v-else class="trash-body">{{ trashedEntry.body }}</pre>
              <EntryAttachments
                v-if="trashedEntry.kind !== 'memory' && !trashedEntry.material"
                :key="trashedEntry.id"
                :entry-id="trashedEntry.id"
                :ready="isReady"
                read-only
                @busy="attachmentBusy = $event"
              />
            </article>
          </div>
        </template>

        <div v-else-if="view === 'trash'" class="pane-message pane-message--empty">
          <p>{{ trashedEntries.length ? '选择条目查看或恢复' : '废纸篓为空' }}</p>
        </div>

        <div v-else class="pane-message pane-message--empty">
          <template v-if="activePage === 'knowledge' && !filteredEntries.length && !showingSearch">
            <p>知识库还是空的。先导入文件或关联已有目录，也可以自己写一篇笔记。</p>
            <button type="button" class="button button--primary" @click="openAddMaterial">添加资料</button>
            <button type="button" class="button" @click="requestNewEntry('note')">新建笔记</button>
          </template>
          <template v-else-if="kindFilter !== 'all' && !filteredEntries.length && !showingSearch">
            <p>这里还没有{{ entryKindLabels[kindFilter] }}</p>
            <button type="button" class="button button--primary" @click="requestNewEntry(kindFilter)">新建{{ entryKindLabels[kindFilter] }}</button>
          </template>
          <template v-else-if="activeEntries.length">
            <p>选择一个条目</p>
            <button v-if="compact" type="button" class="button" @click="toggleNavigation">打开条目列表</button>
          </template>
          <template v-else-if="activePage === 'journal'">
            <p>还没有生活记录。</p>
            <button type="button" class="button button--primary" @click="requestNewEntry('journal')">写第一篇日记</button>
            <button type="button" class="button" @click="requestNewEntry('memory')">新建记忆</button>
          </template>
          <template v-else>
            <button type="button" class="button button--primary" @click="requestNewEntry('note')">新建笔记</button>
            <button type="button" class="button" @click="requestNewEntry('journal')">新建日记</button>
            <button type="button" class="button" @click="requestNewEntry('memory')">新建记忆</button>
          </template>
        </div>
      </main>
    </div>

    <ReviewReports v-if="standaloneReport" ref="reports" dialog-only :entries="recentEntries" :ready="isReady"
      @close="standaloneReport = false" @open-entry="openRelatedEntry($event.id)" />
    <EntryHistory
      v-if="historyTarget"
      :entry-id="historyTarget.id"
      :entry-kind="historyTarget.kind"
      :expected-version="historyTarget.version"
      :can-restore="view === 'active' && !isDirty && !saving && !hasConflict && isReady"
      @close="historyTarget = null"
      @restored="applyRestoredRevision"
    />

    <RelationGraph v-if="graphOrigin" :origin="graphOrigin" @close="graphOrigin = null"
      @open="openGraphNode" />
    <RelationshipsWorkspace
      v-if="relationshipTarget"
      :entry="relationshipTarget.entry"
      :initial-entity="relationshipTarget.entityId"
      :entries="activeEntries"
      @close="relationshipTarget = null"
      @open-entry="openRelatedEntry"
    />

    <TimelineWorkspace
      v-if="timelineOpen"
      @close="timelineOpen = false"
      @open-entry="openTimelineEntry"
    />

    <JournalCalendar
      v-if="journalCalendarOpen"
      :today="localToday()"
      :entries="activeEntries"
      @close="journalCalendarOpen = false"
      @open-entry="openCalendarJournal"
      @write-journal="writeCalendarJournal"
    />

    <OrganizationWorkspace
      v-if="organizationOpen"
      :entries="knowledgeEntries"
      :organization="organization"
      :folders="orderedKnowledgeFolders"
      :inbox-id="knowledgeOrganization.inbox_id"
      :initial-id="draft?.kind === 'memory' ? null : selectedId"
      @close="organizationOpen = false"
      @changed="applyOrganization"
      @folders-changed="knowledgeOrganization = $event"
      @busy="organizationBusy = $event"
    />

    <QuestionsWorkspace
      v-if="questionsOpen"
      @close="questionsOpen = false" @chat="navigate('chat')"
      @open-source="openQuestionSource"
      @saved="refreshLists"
    />

    <Conversations
      v-if="assistantOpen"
      key="assistant-dock"
      presentation="dock"
      :initial-scope="assistantScope"
      :initial-question="assistantInitialQuestion"
      :current-content-title="assistantContextTitle"
      :current-content-id="currentEntrySummary?.id || ''"
      :current-content-kind="currentEntrySummary?.kind"
      @close="closeAssistant"
      @questions="conversationsOpen = false; assistantOpen = false; questionsOpen = true"
      @open-source="openQuestionSource"
      @saved="refreshLists"
    />
    <Conversations
      v-else-if="conversationsOpen"
      key="conversations-page"
      @close="conversationsOpen = false" @questions="navigate('questions')"
      @open-source="openQuestionSource"
      @saved="refreshLists"
    />

    <CloudAudit v-if="cloudAuditOpen" @close="cloudAuditOpen = false" />
    <ModelSettings v-if="modelSettingsOpen" @close="modelSettingsOpen = false" />
    <AutomaticOrganization v-if="autoOrganizationOpen" :module="autoOrganizationModule" @close="autoOrganizationOpen = false"
      @open-source="(source) => { autoOrganizationOpen = false; void openQuestionSource(source) }" />
    <DesktopExtensions v-if="isReady && extensionPage" :page="extensionPage" :entries="activeEntries"
      @close="extensionPage = null" @imported="refreshLists" />
    <FolderWatch v-if="isReady" :key="libraryPath ?? ''" :open="folderWatchOpen"
      @close="folderWatchOpen = false" @changed="refreshLists" />
    <JournalToKnowledge
      v-if="journalCopyOpen && draft?.kind === 'journal' && draft.id"
      :journal="{ id: draft.id, title: draft.title, event_date: draft.eventDate || null }"
      :folders="orderedKnowledgeFolders"
      :inbox-id="knowledgeOrganization.inbox_id"
      :ready="isReady"
      @close="journalCopyOpen = false"
      @copied="journalCopied"
    />
    <KnowledgeAddMenu
      :open="addMaterialOpen"
      :disabled="!isReady || fileTransferBusy"
      @close="addMaterialOpen = false"
      @files="addMaterialAction('files')"
      @folder="addMaterialAction('folder')"
      @watch="addMaterialAction('watch')"
      @web="addMaterialAction('web')"
      @clipboard="addMaterialAction('clipboard')"
      @chat="addMaterialAction('chat')"
    />
    <BackupSchedule v-if="backupScheduleOpen" @close="backupScheduleOpen = false" />
    <BackupPassword v-if="backupPasswordMode" :mode="backupPasswordMode"
      @confirm="confirmBackupPassword" @close="backupPasswordMode = null" />

    <FileContextMenu
      v-if="entryMenu"
      :key="`${entryMenu.entry.id}-${entryMenu.x}-${entryMenu.y}`"
      :x="entryMenu.x"
      :y="entryMenu.y"
      :label="'文件操作：' + entryDisplayTitle(entryMenu.entry)"
      :title="entryDisplayTitle(entryMenu.entry)"
      :meta="entryTypeLabel(entryMenu.entry)"
      :items="entryMenuItems"
      @select="runEntryMenuAction"
      @close="closeEntryContextMenu"
    />

    <SummaryWorkspace
      v-if="summaryTarget"
      :entry-id="summaryTarget.entryId"
      :version="summaryTarget.version"
      :privacy-level="summaryTarget.privacyLevel"
      @close="summaryTarget = null"
      @use-draft="useSummaryAsDraft"
    />

    <MemoryEvolution
      v-if="evolutionId"
      :id="evolutionId"
      :can-merge="canMergeMemory"
      :target-version="draft?.version ?? null"
      @close="evolutionId = null"
      @open="openEvolutionEntry"
      @merged="applyMemoryMerge"
    />
    <MemoryReview v-if="reviewOpen" :entries="activeEntries" @close="reviewOpen = false" @library="navigate('memory-library')" @saved="refreshLists" />
    <MemoryCandidateWorkspace
      v-if="memoryCandidateTarget"
      :entry-id="memoryCandidateTarget.entryId"
      :version="memoryCandidateTarget.version"
      :privacy-level="memoryCandidateTarget.privacyLevel"
      @close="memoryCandidateTarget = null"
      @use-draft="useMemoryCandidateAsDraft"
    />

    <footer class="statusbar" aria-label="工作区状态" :inert="libraryActionBusy">
      <span class="service-status" :title="guidance || message">
        <span class="status-dot" :class="'status-dot--' + status" aria-hidden="true"></span>
        <span role="status">{{ message }}</span>
      </span>
      <span
        v-if="libraryPath && !libraryPathError"
        class="library-location"
        :title="`当前资料库：${libraryPath}${libraryEncrypted ? '（已加密）' : ''}`"
      >
        <span class="symbol" aria-hidden="true">&#xE8B7;</span>
        <span class="visually-hidden">当前资料库：</span>
        <span class="library-location__name">{{ libraryName }}</span>
        <span v-if="libraryEncrypted" class="library-location__name">（已加密）</span>
      </span>
      <button
        v-else-if="libraryPathError && isReady"
        type="button"
        class="library-location library-location--retry"
        title="无法获取当前资料库路径，点击重试"
        @click="loadLibraryPath"
      >
        资料库路径不可用，重试
      </button>
      <span
        :key="feedback?.text ?? 'idle'"
        class="status-feedback"
        :class="{
          'status-feedback--error': feedback?.tone === 'error',
          'status-feedback--success': feedback?.tone === 'success',
        }"
        :title="feedback?.text"
        role="status"
      >{{ feedback?.text }}</span>
    </footer>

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

    <dialog ref="webImportDialog" class="confirmation-dialog clipboard-dialog"
      aria-labelledby="web-import-title" @cancel="importBusy && $event.preventDefault()">
      <form @submit.prevent="submitWebImport">
        <header class="dialog__header">
          <h2 id="web-import-title">导入网址</h2>
          <button type="button" class="button" :disabled="importBusy" @click="webImportDialog?.close()">取消</button>
        </header>
        <div class="dialog__body clipboard-fields">
          <label for="web-import-url">公网网页地址</label>
          <input id="web-import-url" v-model="webImportUrl" type="text" inputmode="url" maxlength="8192"
            autocomplete="off" placeholder="https://example.org/" :disabled="importBusy" autofocus />
          <p>提取网页正文并保存为私人笔记，同时保留原始 HTML。</p>
          <p v-if="webImportError" role="alert">{{ webImportError }}</p>
        </div>
        <footer class="confirmation-dialog__actions">
          <button type="submit" class="button button--primary" :disabled="importBusy || !webImportUrl.trim() || !isReady">
            {{ importBusy ? '正在导入…' : '导入网页' }}
          </button>
        </footer>
      </form>
    </dialog>

    <dialog ref="clipboardDialog" class="confirmation-dialog clipboard-dialog" aria-labelledby="clipboard-title" @cancel="clipboardBusy && $event.preventDefault()">
      <form @submit.prevent="saveClipboardImport">
        <header class="dialog__header">
          <h2 id="clipboard-title">导入剪贴板</h2>
          <button type="button" class="button" :disabled="clipboardBusy" @click="clipboardDialog?.close()">取消</button>
        </header>
        <div class="dialog__body clipboard-fields">
          <label for="clipboard-entry-title">标题（可选）</label>
          <input id="clipboard-entry-title" v-model="clipboardTitle" type="text" maxlength="300" :disabled="clipboardBusy" />
          <label for="clipboard-entry-body">正文</label>
          <textarea id="clipboard-entry-body" v-model="clipboardBody" rows="8" maxlength="5000000" placeholder="在这里粘贴剪贴板文本" :disabled="clipboardBusy"></textarea>
          <p v-if="clipboardError" role="alert">{{ clipboardError }}</p>
        </div>
        <footer class="confirmation-dialog__actions">
          <button type="submit" class="button button--primary" :disabled="clipboardBusy || !clipboardBody.trim() || !isReady">导入为笔记</button>
        </footer>
      </form>
    </dialog>

    <div
      v-if="importDialogOpen && importResults"
      class="dialog-backdrop"
      :inert="libraryActionBusy"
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
            :disabled="importBusy"
            @click="closeImportDialog"
          >
            关闭
          </button>
        </div>

        <div class="dialog__body">
          <template v-if="importProgress && importProgress.total">
            <progress :value="importProgress.completed" :max="importProgress.total" aria-label="导入进度"></progress>
            <p role="status">已处理 {{ importProgress.completed }} / {{ importProgress.total }} 个文件</p>
          </template>
          <button v-if="!importBusy && importDialogResults.some((item) => item.status === 'failed')" type="button" class="button" @click="handleImport('retry')">重试失败项目</button>
          <p v-if="!importBusy && importDialogResults.length === 0">没有文件被导入。</p>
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
                  :disabled="!result.id || !isReady || importBusy"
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
                    importBusy ||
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

    <div
      v-if="libraryActionBusy"
      ref="switchingOverlay"
      class="switching-overlay"
      role="status"
      aria-live="polite"
      tabindex="-1"
    >
      <p class="switching-overlay__card">{{ switchingMessage }}</p>
    </div>
  </div>
</template>

<style scoped>
.privacy-floor-hint {
  margin: -6px 0 14px;
  color: var(--muted);
  font-size: 12px;
  line-height: 1.5;
}

.document-floor {
  display: inline-flex;
  align-items: center;
}

.entry-sources {
  margin: 0 0 20px;
  padding: 14px 16px;
  border: 1px solid var(--line);
  border-radius: 10px;
  background: var(--chrome);
}

.entry-sources__heading {
  display: flex;
  align-items: baseline;
  gap: 10px;
  margin-bottom: 10px;
}

.entry-sources__heading h2 {
  margin: 0;
  font-size: 13px;
}

.entry-sources__heading span {
  color: var(--muted);
  font-size: 12px;
}

.entry-sources__list {
  display: grid;
  gap: 12px;
  margin: 0;
  padding: 0;
  list-style: none;
}

.entry-source {
  display: grid;
  gap: 4px;
}

.entry-source__meta {
  display: flex;
  align-items: center;
  gap: 8px;
  color: var(--muted);
  font-size: 12px;
}

.entry-source__status {
  padding: 1px 7px;
  border-radius: 999px;
  background: var(--surface);
  border: 1px solid var(--line);
}

.entry-source__status--changed {
  color: var(--warning);
}

.entry-source__status--unavailable,
.entry-source__status--forgotten {
  color: var(--error);
}

.entry-source__title {
  justify-self: start;
  padding: 0;
  border: 0;
  background: none;
  color: var(--accent);
  font: inherit;
  font-weight: 600;
  text-align: left;
  cursor: pointer;
}

span.entry-source__title {
  color: inherit;
  cursor: default;
}

.entry-source__excerpt {
  margin: 2px 0 0;
  padding-left: 10px;
  border-left: 3px solid var(--line);
  color: var(--muted);
  font-size: 12px;
  line-height: 1.6;
  white-space: pre-wrap;
}

.entry-source__excerpt-label {
  color: inherit;
}

.entry-source__hint {
  margin: 2px 0 0;
  color: var(--muted);
  font-size: 12px;
}
</style>
