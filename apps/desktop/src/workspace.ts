import { Channel, invoke } from '@tauri-apps/api/core'

export type EntryKind = 'note' | 'journal'
export type ModelTask =
  | 'question'
  | 'analysis'
  | 'timeline'
export type ModelProvider = 'GPT' | 'DeepSeek' | '兼容 API' | '本地模型'

export interface ModelProfile {
  id: string
  revision: string
  name: string
  provider: ModelProvider
  model: string
  endpoint: string
  input_price: number
  output_price: number
  input_limit: number
}

export interface ModelSettings {
  profiles: ModelProfile[]
  assignments: Partial<Record<ModelTask, string>>
  fallbacks?: Partial<Record<ModelTask, string>>
}

export function getModelSettings(): Promise<ModelSettings> {
  return invoke('workspace_model_settings', { action: 'list' })
}

export function saveModelProfile(data: Omit<ModelProfile, 'id' | 'revision'> & {
  id?: string
  revision?: string
  api_key?: string
}): Promise<ModelProfile> {
  return invoke('workspace_model_settings', { action: 'save', data })
}

export function assignModel(task: ModelTask, id: string, fallback = false): Promise<void> {
  return invoke('workspace_model_settings', { action: 'assign', data: { task, id: id || null, fallback } })
}

export function deleteModel(id: string): Promise<void> {
  return invoke('workspace_model_settings', { action: 'delete', data: { id } })
}

export function inspectModel(action: 'models' | 'probe', data: {
  id?: string, revision?: string, name: string, provider: ModelProvider,
  model: string, endpoint: string, api_key?: string,
}): Promise<{ models?: string[], available?: boolean }> {
  return invoke('workspace_model_settings', { action, data })
}

export interface OrganizationContent {
  summary: string
  keywords: string[]
  tags: string[]
  category: string | null
}

export interface AutomaticResult {
  id: string
  entry_id: string
  title: string
  source_version: number
  current_version: number
  source_deleted: string | null
  status: 'running' | 'ready' | 'failed' | 'stale' | 'withdrawn'
  detail: string | null
  retryable: boolean
  result: OrganizationContent | null
  locked: number
  is_private: number
  updated_at: string
}

export interface AutomaticOrganization {
  module: 'knowledge' | 'journal'
  state: 'disabled' | 'active' | 'budget' | 'profile'
  profile_id: string | null
  categories: string[]
  allowed_categories: string[]
  records: AutomaticResult[]
  next_offset: number | null
}

export function getAutomaticOrganization(
  offset = 0,
  module: 'knowledge' | 'journal' = 'knowledge',
): Promise<AutomaticOrganization> {
  return invoke('workspace_auto_organization', { action: 'list', data: { offset, module } })
}

export function enableAutomaticOrganization(
  profile: ModelProfile,
  categories: string[],
  module: 'knowledge' | 'journal' = 'knowledge',
): Promise<void> {
  return invoke('workspace_auto_organization', { action: 'enable', data: {
    module, profile_id: profile.id, revision: profile.revision, categories,
  } })
}

export function disableAutomaticOrganization(module: 'knowledge' | 'journal' = 'knowledge'): Promise<void> {
  return invoke('workspace_auto_organization', { action: 'disable', data: { module } })
}

export interface AutoMemoryState {
  module: 'knowledge' | 'journal'
  state: 'disabled' | 'active' | 'budget' | 'profile'
  profile_id: string | null
}

export function getAutoMemoryState(module: 'knowledge' | 'journal' = 'knowledge'): Promise<AutoMemoryState> {
  return invoke('workspace_auto_organization', { action: 'memory', data: { module } })
}

export function enableAutoMemory(
  profile: ModelProfile,
  module: 'knowledge' | 'journal' = 'knowledge',
): Promise<void> {
  return invoke('workspace_auto_organization', { action: 'memory-enable', data: {
    module, profile_id: profile.id, revision: profile.revision,
  } })
}

export function disableAutoMemory(module: 'knowledge' | 'journal' = 'knowledge'): Promise<void> {
  return invoke('workspace_auto_organization', { action: 'memory-disable', data: { module } })
}

export type FolderWatchStatus = { enabled: false } | {
  enabled: true
  path: string
  imported: number
  duplicates: number
  restore_needed: number
  failed: number
  pending: number
  last_error: string | null
  last_scan: string
}

export function folderWatch(action: 'status' | 'start' | 'scan' | 'stop'): Promise<FolderWatchStatus | null> {
  return invoke('workspace_folder_watch', { action })
}

export type BackupScheduleStatus = { enabled: false } | {
  enabled: true
  parent: string
  include_private: boolean
  last_path: string | null
  last_error: string | null
}

export function backupSchedule(
  action: 'status' | 'enable' | 'disable', includePrivate?: boolean,
): Promise<BackupScheduleStatus | null> {
  return invoke('workspace_backup_schedule', { action, include_private: includePrivate })
}

export function updateAutomaticResult(record: AutomaticResult, action: 'edit' | 'lock' | 'unlock' | 'withdraw' | 'retry',
  content?: OrganizationContent): Promise<void> {
  return invoke('workspace_auto_organization', { action: 'result', data: {
    id: record.id, expected_updated_at: record.updated_at, action, content,
  } })
}

export type ReviewReportStatus = 'new' | 'saved' | 'ignored'
export type ReviewReportAction = 'view' | 'save' | 'ignore' | 'reset'

export interface ReviewReportQuery {
  date_from: string
  date_to: string
  q?: string
  action?: ReviewReportAction
  fingerprint?: string
}

export interface ReviewReportTopic {
  name: string
  count: number
}

export interface ReviewReportItem {
  entry_id: string
  version: number
  title: string
  day: string
  summary: string
  category: string | null
  keywords: string[]
  tags: string[]
}

export interface ReviewReportComparison {
  name: string
  count: number
  days: number
  first: ReviewReportItem
  last: ReviewReportItem
  months?: { month: string; count: number }[]
}

export interface ReviewReport {
  fingerprint: string
  status: ReviewReportStatus
  total: number
  topics: ReviewReportTopic[]
  comparisons: ReviewReportComparison[]
  items: ReviewReportItem[]
  goals?: {
    origin: ReviewReportItem
    latest: ReviewReportItem | null
    topic: string
  }[]
}

export interface ReviewPeriod {
  kind: 'week' | 'month'
  date_from: string
  date_to: string
}

export function reviewSchedule(): Promise<{ periods: ReviewPeriod[]; failed: boolean }> {
  return invoke('workspace_auto_organization', { action: 'report-schedule' })
}

export function reviewReports(data: ReviewReportQuery): Promise<ReviewReport> {
  return invoke<ReviewReport>('workspace_auto_organization', { action: 'reports', data })
}

export interface ReportInsightQuery {
  date_from: string
  date_to: string
  q?: string
  profile_id?: string
  redact?: boolean
}

export interface ReportInsightSource {
  number: number
  entry_id: string
  day: string
  title: string
  summary: string
  category: string | null
  keywords: string[]
  tags: string[]
}

export interface ReportInsightPreview {
  preview_id: string | null
  date_from: string
  date_to: string
  q: string
  total: number
  omitted: number
  sources: ReportInsightSource[]
  provider: string
  model: string
  endpoint: string
  estimated_points: number
  usage: SummaryUsage | null
  configured: boolean
}

export interface ReportInsightLine {
  text: string
  sources: number[]
}

export interface ReportInsightResult {
  focus: string
  themes: string[]
  insights: ReportInsightLine[]
  changes: ReportInsightLine[]
  open_loops: ReportInsightLine[]
  total: number
  omitted: number
  sources: ReportInsightSource[]
  usage: SummaryUsage | null
}

export function previewReportInsights(data: ReportInsightQuery): Promise<ReportInsightPreview> {
  return invoke<ReportInsightPreview>('workspace_auto_organization', {
    action: 'report-insights-preview',
    data,
  })
}

export function generateReportInsights(data: { preview_id: string }): Promise<ReportInsightResult> {
  return invoke<ReportInsightResult>('workspace_auto_organization', {
    action: 'report-insights-generate',
    data,
  })
}

export interface StructureEvent {
  date: string
  text: string
}

export interface StructurePreview {
  preview_id: string | null
  entry_id: string
  version: number
  title: string
  excerpt: string
  provider: string
  model: string
  endpoint: string
  estimated_points: number
  usage: SummaryUsage | null
  configured: boolean
}

export interface StructureResult {
  title: string
  version: number
  people: string[]
  events: StructureEvent[]
  places: string[]
  tasks: string[]
  usage: SummaryUsage | null
}

export function previewStructure(data: {
  entry_id: string
  profile_id?: string
  redact?: boolean
}): Promise<StructurePreview> {
  return invoke<StructurePreview>('workspace_auto_organization', {
    action: 'extraction-preview',
    data,
  })
}

export function generateStructure(data: { preview_id: string }): Promise<StructureResult> {
  return invoke<StructureResult>('workspace_auto_organization', {
    action: 'extraction-generate',
    data,
  })
}

export interface DuplicateCandidate {
  entry_id: string
  title: string
  excerpt: string
}

export interface DuplicatePreview {
  preview_id: string | null
  entry_id: string
  version: number
  title: string
  excerpt: string
  candidates: DuplicateCandidate[]
  provider: string
  model: string
  endpoint: string
  estimated_points: number
  usage: SummaryUsage | null
  configured: boolean
}

export interface DuplicateItem {
  entry_id: string
  title: string
  level: 'exact' | 'near'
  reason: string
}

export interface DuplicateResult {
  duplicates: DuplicateItem[]
  candidates: number
  version: number
  usage: SummaryUsage | null
}

export function previewDuplicates(data: {
  entry_id: string
  profile_id?: string
  redact?: boolean
}): Promise<DuplicatePreview> {
  return invoke<DuplicatePreview>('workspace_auto_organization', {
    action: 'duplicates-preview',
    data,
  })
}

export function generateDuplicates(data: { preview_id: string }): Promise<DuplicateResult> {
  return invoke<DuplicateResult>('workspace_auto_organization', {
    action: 'duplicates-generate',
    data,
  })
}
export type PrivacyLevel = 'normal' | 'private'
export type PrivacyFloor = Exclude<PrivacyLevel, 'normal'>

export const privacyLabels: Record<PrivacyLevel, string> = {
  normal: '普通',
  private: '私密',
}

export function normalizePrivacyLevel(
  level?: string | null,
  isPrivate = false,
): PrivacyLevel {
  if (level === 'normal') return 'normal'
  if (level === 'private' || level === 'local_only') return 'private'
  return isPrivate ? 'private' : 'normal'
}

export const memoryTypeLabels = {
  person: '人物', event: '事件', idea: '想法', state: '状态', knowledge: '知识',
} as const
export type MemoryType = keyof typeof memoryTypeLabels

export type MemoryNature = 'fact' | 'opinion' | 'inference'

export const memoryNatureLabels: Record<MemoryNature, string> = {
  fact: '事实记录',
  opinion: '个人观点',
  inference: 'AI 推断',
}

export interface MemorySourceRequest {
  entry_id: string
  version: number
  start: number | null
  end: number | null
}

export interface MemorySource extends MemorySourceRequest {
  title: string
  excerpt: string | null
  current_version: number | null
  status: 'current' | 'changed' | 'unavailable'
}

export interface MemoryDetails {
  memory_type: MemoryType | null
  nature: MemoryNature
  locked: boolean
  sources: MemorySource[]
}

export interface MemorySnapshot extends Omit<EntryWriteData, 'kind'> {
  review?: { id: string; queued_at: string; source_id: string }
  memory_type: MemoryType | null
  nature: MemoryNature
  sources: MemorySource[]
}

export interface EntrySummary {
  memory_type?: MemoryType | null
  material?: MaterialDetails
  id: string
  kind: EntryKind
  title: string
  annotation?: string
  event_date: string | null
  category: string | null
  tags: string[]
  private: boolean
  created_at: string
  updated_at: string
  deleted_at: string | null
  version: number
  excerpt?: string
  word_count?: number
}

export type MaterialType =
  | 'image'
  | 'pdf'
  | 'audio'
  | 'video'
  | 'word'
  | 'spreadsheet'
  | 'text'
  | 'file'

export interface MaterialDetails {
  entry_id: string
  storage: 'managed' | 'linked'
  type: MaterialType
  name: string
  media_type: string
  byte_size: number
  source_id: string | null
  source_name: string | null
  state: 'available' | 'missing' | 'detached'
}

export interface KnowledgeSource {
  id: string
  kind: 'folder'
  name: string
  path: string
  recursive: boolean
  index_text: boolean
  enabled: boolean
  item_count: number
  created_at: string
  updated_at: string
  last_scan_at: string | null
  last_error: string | null
}

export interface KnowledgeFolder {
  id: string
  name: string
  parent_id: string | null
  system_key: 'inbox' | null
  direct_count: number
  total_count: number
  depth: number
  created_at: string
  updated_at: string
}

export interface KnowledgeOrganization {
  folders: KnowledgeFolder[]
  assignments: Record<string, string>
}

export interface KnowledgeCopyDetails {
  source_entry_id: string
  source_title: string
  source_event_date: string | null
  source_version: number
  current_version: number
  status: 'current' | 'changed' | 'unavailable'
  created_at: string
  updated_at: string
}

export interface KnowledgeCopyLink {
  entry_id: string
  title: string
  version: number
  source_version: number
  status: 'current' | 'unavailable'
  updated_at: string
}

export function materialContentUrl(id: string): string {
  return `http://material.localhost/content/${encodeURIComponent(id)}`
}

export function listKnowledgeSources(): Promise<KnowledgeSource[]> {
  return invoke('workspace_knowledge_source', { action: 'sources' })
}

export function startKnowledgeSource(data: {
  recursive: boolean
  index_text: boolean
}): Promise<KnowledgeSource> {
  return invoke('workspace_knowledge_source', { action: 'start', data })
}

export function scanKnowledgeSource(id: string): Promise<KnowledgeSource> {
  return invoke('workspace_knowledge_source', { action: 'scan', source_id: id })
}

export function toggleKnowledgeSource(id: string, enabled: boolean): Promise<KnowledgeSource> {
  return invoke('workspace_knowledge_source', {
    action: 'toggle',
    source_id: id,
    data: { enabled },
  })
}

export function importLinkedMaterial(id: string): Promise<MaterialDetails> {
  return invoke('workspace_knowledge_source', { action: 'import_material', source_id: id })
}

export function getKnowledgeOrganization(): Promise<KnowledgeOrganization> {
  return invoke('workspace_knowledge_source', { action: 'folders' })
}

export function createKnowledgeFolder(name: string, parentId: string | null = null): Promise<KnowledgeOrganization> {
  return invoke('workspace_knowledge_source', {
    action: 'create_folder',
    data: { name, parent_id: parentId },
  })
}

export function updateKnowledgeFolder(
  id: string,
  data: { name?: string; parent_id?: string | null },
): Promise<KnowledgeOrganization> {
  return invoke('workspace_knowledge_source', {
    action: 'update_folder',
    source_id: id,
    data,
  })
}

export function dissolveKnowledgeFolder(id: string): Promise<KnowledgeOrganization> {
  return invoke('workspace_knowledge_source', { action: 'dissolve_folder', source_id: id })
}

export function trashKnowledgeFolder(id: string, entryCount: number, subfolderCount: number): Promise<KnowledgeOrganization> {
  return invoke('workspace_knowledge_source', {
    action: 'trash_folder',
    source_id: id,
    data: { entry_count: entryCount, subfolder_count: subfolderCount },
  })
}

export function assignKnowledgeFolder(id: string | null, entryIds: string[]): Promise<KnowledgeOrganization> {
  return invoke('workspace_knowledge_source', {
    action: id ? 'assign_folder' : 'unassign_folder',
    source_id: id ?? undefined,
    data: { ids: entryIds },
  })
}

export function copyJournalToKnowledge(data: {
  journal_id: string
  folder_id: string | null
  title: string
  include_summary: boolean
}): Promise<Entry> {
  return invoke('workspace_knowledge_source', { action: 'copy_journal', data })
}

export function refreshKnowledgeCopy(
  id: string,
  expectedVersion: number,
  includeSummary = false,
): Promise<Entry> {
  return invoke('workspace_knowledge_source', {
    action: 'refresh_copy',
    source_id: id,
    data: { expected_version: expectedVersion, include_summary: includeSummary },
  })
}

export type EntrySourceStatus = 'current' | 'changed' | 'unavailable' | 'forgotten' | 'legacy'

export interface EntrySourceReference {
  entry_id: string
  title: string
  /** Captured source version; null for a legacy v17 id-only link. */
  version: number | null
  start: number | null
  end: number | null
  excerpt: string | null
  recorded_at: string | null
  current_version: number | null
  status: EntrySourceStatus
}

export interface Entry extends EntrySummary {
  body: string
  privacy_level?: PrivacyLevel
  /** Read-only minimum for chat notes that cite saved sources. */
  privacy_floor?: PrivacyFloor | null
  /** Immutable answer/chat source snapshots with a derived trace status. */
  source_references?: EntrySourceReference[]
  knowledge_copy?: KnowledgeCopyDetails
  knowledge_copies?: KnowledgeCopyLink[]
  memory?: MemoryDetails
}

export interface EntryAttachment {
  id: string
  name: string
  media_type: string
  byte_size: number
  sha256: string
  created_at: string
  original?: boolean
}

export interface AttachmentResult {
  name: string
  status: 'added' | 'duplicate' | 'failed'
  detail?: string
}

export function listAttachments(id: string): Promise<EntryAttachment[]> {
  return invoke('workspace_attachments', { action: 'list', id })
}

export function addAttachments(id: string): Promise<AttachmentResult[] | null> {
  return invoke('workspace_attachments', { action: 'add', id })
}

export function removeAttachment(id: string, attachmentId: string): Promise<{ id: string }> {
  return invoke('workspace_attachments', { action: 'remove', id, attachment_id: attachmentId })
}

export function saveAttachment(id: string, attachment: EntryAttachment): Promise<{ path: string } | null> {
  return invoke('workspace_attachments', { action: 'save', id, attachment_id: attachment.id, name: attachment.name })
}

export interface EntrySearchQuery {
  q: string
  kind: EntryKind | null
  date_from: string | null
  date_to: string | null
  tag: string | null
  category?: string | null
  organization?: OrganizationView
  semantic?: boolean
  offset: number
}

export type OrganizationView = 'active' | 'favorite' | 'private'
export type OrganizationAction = 'create_category' | 'add_category' | 'remove_category' | 'favorite' | 'unfavorite'

export interface Organization {
  categories: string[]
  entries: Record<string, { categories: string[]; favorite: boolean; archived: boolean }>
}

export interface CloudAuditRecord {
  id: string
  workflow: string
  provider: string
  model: string
  endpoint: string
  sent_at: string
  status: 'attempted' | 'responded' | 'rejected' | 'uncertain'
  is_private: number
}

export function getCloudAudit(offset: number): Promise<{ records: CloudAuditRecord[]; next_offset: number | null }> {
  return invoke('workspace_cloud_audit', { offset })
}

export function getCloudRequest(requestId: string): Promise<CloudAuditRecord & { request_body: string }> {
  return invoke('workspace_cloud_audit', { request_id: requestId })
}

export function getOrganization(): Promise<Organization> {
  return invoke('workspace_organization')
}

export function changeOrganization(action: OrganizationAction, ids: string[], category?: string): Promise<Organization> {
  return invoke('workspace_organization', { data: {
    action, ids, category, scope: 'knowledge',
  } })
}

export type RecallReason = 'direct' | 'relation' | 'entity' | 'source' | 'semantic'

export interface EntrySearchResult extends EntrySummary {
  snippet: string
  recall_reason?: RecallReason
  similarity?: number
}

export interface EntrySearchPage {
  results: EntrySearchResult[]
  next_offset: number | null
  indexing?: { done: number; total: number }
}

export interface TimelineQuery {
  q?: string | null
  tag?: string | null
  category?: string | null
  memory_type?: MemoryType | null
  kind: EntryKind | null
  entity_id: string | null
  date_from: string | null
  date_to: string | null
  offset: number
}

export type TimelineDateSource = 'event' | 'created'

export interface TimelineItem extends EntrySummary {
  timeline_date: string
  date_source: TimelineDateSource
}

export interface TimelinePage {
  results: TimelineItem[]
  next_offset: number | null
}

export interface EntryWriteData {
  kind: EntryKind
  title: string
  body: string
  annotation?: string
  event_date: string | null
  category: string | null
  tags: string[]
  private: boolean
  privacy_level?: PrivacyLevel
}

export interface EntryUpdateData extends EntryWriteData {
  expected_version: number
}

interface MemoryRevisionSummary {
  event_date?: string | null
  reviewed?: boolean
  version: number
  saved_at: string
}

interface MemoryRevision extends MemoryRevisionSummary {
  snapshot: MemorySnapshot
}

export interface EntryRevision extends MemoryRevisionSummary {
  snapshot: EntryWriteData
}

export function entryHistory(id: string): Promise<MemoryRevisionSummary[]> {
  return invoke('workspace_entry_history', { id })
}

export function entryRevision(id: string, version: number): Promise<EntryRevision> {
  return invoke('workspace_entry_history', { id, version })
}

export function restoreEntryRevision(id: string, version: number, expectedVersion: number): Promise<Entry> {
  return invoke('workspace_entry_history', { id, version, expected_version: expectedVersion })
}

export type SummaryMode = 'simulation' | 'deepseek'

/**
 * Amounts are integer drill points for `simulation` and integer micro-USD for
 * `deepseek`; the two modes use separate ledgers.
 */
export interface UsageBreakdown {
  name: string | null
  spent: number
  reserved: number
}

export interface SummaryUsage {
  month: string
  monthly_limit: number
  spent: number
  reserved: number
  available: number
  mode?: SummaryMode
  day?: string
  daily_limit?: number | null
  daily_spent?: number
  daily_reserved?: number
  by_model?: UsageBreakdown[]
  by_task?: UsageBreakdown[]
  tokens_month?: SummaryTokenUsage & { missing: number }
  tokens_day?: SummaryTokenUsage & { missing: number }
}

export interface SummaryTokenUsage {
  input_tokens: number
  output_tokens: number
  cached_input_tokens: number
}

export interface SummaryPreview {
  preview_id: string
  provider: string
  model: string
  source: MemorySource
  /** Exact title and excerpt the backend will send after optional redaction. */
  outbound?: { title: string; excerpt: string }
  estimated_points: number
  usage: SummaryUsage
  mode: SummaryMode
  endpoint?: string | null
  /** Present when this preview matched the local 30-minute cloud summary cache. */
  cached_text?: string
}

export interface SummaryResult {
  text: string
  source: MemorySource
  usage: SummaryUsage
  mode: SummaryMode
  token_usage?: SummaryTokenUsage | null
}

export interface MemoryMergeData {
  expected_version: number
  other_id: string
  other_version: number
  trash_other: boolean
}

export function mergeMemory(id: string, data: MemoryMergeData): Promise<Entry> {
  return invoke('workspace_memory', { action: 'merge', id, data })
}

export interface EvolutionItem {
  id: string
  title: string
  event_date: string | null
  created_at: string
  excerpt: string
  truncated: boolean
  nature: MemoryNature
  memory_type: MemoryType | null
  privacy_level: PrivacyLevel
  locked: boolean
  signal: 'anchor' | 'same' | 'opposite' | 'quantity' | 'different'
  semantic_hint: 'possible_duplicate' | 'possible_conflict' | null
  semantic_similarity: number | null
  timing: 'unknown' | 'same_day' | 'different_day'
}

export interface EvolutionPage {
  title: string
  event_date: string | null
  excerpt: string
  tags: string[]
  results: EvolutionItem[]
  next_offset: number | null
}

export function memoryEvolution(id: string, tag: string | null, offset: number, cross_source = false): Promise<EvolutionPage> {
  return invoke('workspace_memory', { action: 'evolution', id, data: { tag, offset, cross_source } })
}

export function memoryHistory(id: string): Promise<MemoryRevisionSummary[]> {
  return invoke('workspace_memory', { action: 'history', id })
}

export function memoryRevision(id: string, version: number): Promise<MemoryRevision> {
  return invoke('workspace_memory', { action: 'revision', id, data: { version } })
}

export function restoreMemoryRevision(id: string, version: number, expectedVersion: number): Promise<Entry> {
  return invoke('workspace_memory', { action: 'restore_revision', id, data: { version, expected_version: expectedVersion } })
}

export function lockMemory(id: string, locked: boolean, expectedVersion: number): Promise<Entry> {
  return invoke('workspace_memory', { action: 'lock', id, data: { locked, expected_version: expectedVersion } })
}

export function forgetMemory(id: string, expectedVersion: number): Promise<void> {
  return invoke('workspace_memory', { action: 'forget', id, data: { expected_version: expectedVersion } })
}

export function summaryStatus(mode: SummaryMode = 'simulation'): Promise<SummaryUsage> {
  return invoke<SummaryUsage>('workspace_summary', {
    action: 'status',
    data: { mode },
  })
}

export function summaryBudget(
  monthlyLimit: number,
  mode: SummaryMode = 'simulation',
  dailyLimit?: number | null,
): Promise<SummaryUsage> {
  return invoke<SummaryUsage>('workspace_summary', {
    action: 'budget',
    data: {
      monthly_limit: monthlyLimit,
      mode,
      ...(dailyLimit === undefined ? {} : { daily_limit: dailyLimit }),
    },
  })
}

export function summaryPreview(
  entryId: string,
  version: number,
  mode: SummaryMode = 'simulation',
  allowPrivate = false,
  profileId?: string,
  redact = true,
): Promise<SummaryPreview> {
  return invoke<SummaryPreview>('workspace_summary', {
    action: 'preview',
    data: { entry_id: entryId, version, mode, allow_private: allowPrivate, profile_id: profileId, redact },
  })
}

export function summaryGenerate(previewId: string): Promise<SummaryResult> {
  return invoke<SummaryResult>('workspace_summary', {
    action: 'generate',
    data: { preview_id: previewId },
  })
}

export function summaryCancel(previewId: string): Promise<{ canceled: boolean }> {
  return invoke('workspace_summary', { action: 'cancel', data: { preview_id: previewId } })
}

export interface CandidatePreview {
  preview_id: string | null
  source: MemorySource
  /** Exact title and excerpt the backend will send after optional redaction. */
  outbound?: { title: string; excerpt: string }
  provider: string
  model: string
  endpoint: string
  estimated_points: number
  configured: boolean
  usage: SummaryUsage
}

export interface CandidateResult {
  candidate: { title: string; body: string } | null
  source: MemorySource
  usage: SummaryUsage
}

export type PendingReview = { id: string; created_at: string } & (
  | { blocked: string; source?: never }
  | { blocked?: never; source: MemorySource; title: string; body: string; private: boolean }
)

export function queueMemory(source: MemorySource, title: string, body: string): Promise<{ id: string }> {
  const { entry_id, version, start, end } = source
  return invoke('workspace_memory_candidate', { action: 'queue', data: { entry_id, version, start, end, title, body } })
}

export function pendingReviews(): Promise<PendingReview[]> {
  return invoke('workspace_memory_candidate', { action: 'reviews', data: {} })
}

export interface ReviewMatch {
  id: string
  title: string
  excerpt: string
  event_date: string | null
  created_at: string
  same_body: boolean
  locked: boolean
  privacy_level: PrivacyLevel
}

export function compareReview(id: string): Promise<ReviewMatch[]> {
  return invoke('workspace_memory_candidate', { action: 'compare', data: { id } })
}

export function dismissReview(id: string): Promise<{ dismissed: boolean }> {
  return invoke('workspace_memory_candidate', { action: 'dismiss', data: { id } })
}

export function memoryCandidatePreview(
  entryId: string,
  version: number,
  start: number,
  end: number,
  allowPrivate = false,
  profileId?: string,
  redact = true,
): Promise<CandidatePreview> {
  return invoke<CandidatePreview>('workspace_memory_candidate', {
    action: 'preview',
    data: { entry_id: entryId, version, start, end, allow_private: allowPrivate, profile_id: profileId, redact },
  })
}

export function memoryCandidateGenerate(previewId: string): Promise<CandidateResult> {
  return invoke<CandidateResult>('workspace_memory_candidate', {
    action: 'generate',
    data: { preview_id: previewId },
  })
}

export function memoryCandidateCancel(previewId: string): Promise<{ canceled: boolean }> {
  return invoke('workspace_memory_candidate', { action: 'cancel', data: { preview_id: previewId } })
}

export interface QuestionSource {
  id: string
  entry_id: string
  title: string
  version: number
  recorded_at: string
  private: boolean
  excerpt: string
  start: number
  end: number
}

export interface QuestionPreview {
  preview_id: string | null
  question: string
  sources: QuestionSource[]
  provider: string
  model: string
  endpoint: string
  estimated_points: number
  usage: SummaryUsage | null
  configured: boolean
}

export interface QuestionParagraph {
  text: string
  source_ids: string[]
}

export interface QuestionResult {
  insufficient: boolean
  paragraphs: QuestionParagraph[]
  sources: QuestionSource[]
  usage: SummaryUsage
  /** Present only when an answer is grounded enough to save within 30 minutes. */
  save_id: string | null
}

export function questionPreview(
  question: string,
  keywords: string,
  includePrivate = false,
  profileId?: string,
  redact = true,
): Promise<QuestionPreview> {
  return invoke<QuestionPreview>('workspace_questions', {
    action: 'preview',
    data: { question, keywords, include_private: includePrivate, profile_id: profileId, redact },
  })
}

export function questionGenerate(
  previewId: string,
  sourceIds: string[],
): Promise<QuestionResult> {
  return invoke<QuestionResult>('workspace_questions', {
    action: 'generate',
    data: { preview_id: previewId, source_ids: sourceIds },
  })
}

export function questionCancel(previewId: string): Promise<{ canceled: boolean }> {
  return invoke('workspace_questions', { action: 'cancel', data: { preview_id: previewId } })
}

export function questionSaveNote(saveId: string): Promise<Entry> {
  return invoke<Entry>('workspace_questions', {
    action: 'save-note',
    data: { save_id: saveId },
  })
}

export type ImportStatus =
  | 'imported'
  | 'duplicate'
  | 'restore_needed'
  | 'failed'

export interface ImportOutcome {
  name: string
  status: ImportStatus
  id: string | null
  version: number | null
  detail: string | null
}

export interface ExportOutcome {
  path: string
  entries: number
  originals: number
  entities: number
  relations: number
}

export interface BackupOutcome {
  path: string
  entries: number
  originals: number
}

export interface OpenLibraryOutcome {
  path: string
}

export function listEntries(deleted: boolean): Promise<EntrySummary[]> {
  return invoke<EntrySummary[]>('workspace_entries', { deleted })
}

export function getEntry(id: string): Promise<Entry> {
  return invoke<Entry>('workspace_entry', { id })
}

export function searchEntries(data: EntrySearchQuery): Promise<EntrySearchPage> {
  return invoke<EntrySearchPage>('workspace_search', { data })
}

export function rebuildSearchIndex(): Promise<{ indexed: number }> {
  return invoke<{ indexed: number }>('workspace_rebuild_search')
}

export function timelineEntries(data: TimelineQuery): Promise<TimelinePage> {
  return invoke<TimelinePage>('workspace_timeline', { data })
}

export function createEntry(data: EntryWriteData): Promise<Entry> {
  return invoke<Entry>('workspace_create', { data })
}

export function updateEntry(
  id: string,
  data: EntryUpdateData,
): Promise<Entry> {
  return invoke<Entry>('workspace_update', { id, data })
}

export function trashEntry(
  id: string,
  expectedVersion: number,
): Promise<void> {
  return invoke<void>('workspace_trash', {
    id,
    expected_version: expectedVersion,
  })
}

export function restoreEntry(
  id: string,
  expectedVersion: number,
): Promise<void> {
  return invoke<void>('workspace_restore', {
    id,
    expected_version: expectedVersion,
  })
}

export type BulkEntryAction = 'trash' | 'restore' | 'purge'

export interface BulkEntryResult {
  action: BulkEntryAction
  ids: string[]
  purged_files: number
}

export function bulkEntries(action: BulkEntryAction, ids: string[]): Promise<BulkEntryResult> {
  return invoke<BulkEntryResult>('workspace_bulk_entries', { action, ids })
}

export type ImportMode = 'files' | 'folder' | 'retry'

export interface ImportProgress {
  completed: number
  total: number
  result: ImportOutcome | null
}

export function importEntries(mode: ImportMode, update: (event: ImportProgress) => void): Promise<ImportOutcome[] | null> {
  const progress = new Channel<ImportProgress>()
  progress.onmessage = update
  return invoke<ImportOutcome[] | null>('workspace_import', { mode, progress })
}

export function importWebPage(url: string): Promise<ImportOutcome> {
  return invoke<ImportOutcome>('workspace_import_web', { url })
}

export function exportEntries(
  includePrivate: boolean,
): Promise<ExportOutcome | null> {
  return invoke<ExportOutcome | null>('workspace_export', {
    include_private: includePrivate,
  })
}

export function backupWorkspace(
  includePrivate: boolean,
  password?: string,
): Promise<BackupOutcome | null> {
  return invoke<BackupOutcome | null>('workspace_backup', {
    include_private: includePrivate,
    password,
  })
}

export function restoreWorkspaceBackup(password?: string): Promise<BackupOutcome | null> {
  return invoke<BackupOutcome | null>('workspace_restore_backup', { password })
}

export function encryptWorkspaceLibrary(): Promise<BackupOutcome | null> {
  return invoke<BackupOutcome | null>('workspace_encrypt_library')
}

export function openWorkspaceLibrary(
  restored: boolean,
): Promise<OpenLibraryOutcome | null> {
  return invoke<OpenLibraryOutcome | null>('workspace_open_library', {
    restored,
  })
}

export function workspaceLibraryPath(): Promise<string | null> {
  return invoke<string | null>('workspace_library_path', {})
}

export function workspaceIsEncrypted(): Promise<boolean | null> {
  return invoke<boolean | null>('workspace_is_encrypted')
}

export function workspaceErrorText(error: unknown): string {
  if (typeof error === 'string') {
    return error
  }

  if (error instanceof Error) {
    return error.message
  }

  if (error && typeof error === 'object') {
    const record = error as Record<string, unknown>
    for (const key of ['message', 'detail', 'error', 'code']) {
      const value = record[key]
      if (typeof value === 'string' && value) {
        return value
      }
    }

    try {
      return JSON.stringify(error)
    } catch {
      return ''
    }
  }

  return ''
}

export function isWorkspaceError(error: unknown, code: string): boolean {
  const text = workspaceErrorText(error)
  if (text.includes(code)) {
    return true
  }

  if (error && typeof error === 'object') {
    try {
      return JSON.stringify(error).includes(code)
    } catch {
      return false
    }
  }

  return false
}

export const materialTypeLabels: Record<MaterialType, string> = {
  image: '图片',
  pdf: 'PDF',
  audio: '音频',
  video: '视频',
  word: 'Word 文档',
  spreadsheet: 'Excel 表格',
  text: '文本文档',
  file: '文件',
}

export const entryKindLabels: Record<EntryKind, string> = {
  note: '笔记',
  journal: '日记',
}

// 列表和编辑器统一使用同一个类型与标题口径，避免同一资料在不同页面显示成不同名称。
export function entryTypeLabel(
  entry: Pick<EntrySummary, 'kind' | 'material'>,
): string {
  if (entry.kind === 'note' && entry.material) {
    return materialTypeLabels[entry.material.type]
  }
  return entryKindLabels[entry.kind]
}

export function entryDisplayTitle(
  entry: Pick<EntrySummary, 'kind' | 'title' | 'event_date' | 'updated_at'>,
): string {
  if (entry.title?.trim()) {
    return entry.title.trim()
  }
  if (entry.kind !== 'journal') {
    return '未命名资料'
  }
  const value = entry.event_date || entry.updated_at
  if (/^\d{4}-\d{2}-\d{2}$/.test(value)) {
    return `${value} · 无题`
  }
  const date = new Date(value)
  if (!value || Number.isNaN(date.getTime())) {
    return '无题日记'
  }
  const month = String(date.getMonth() + 1).padStart(2, '0')
  const day = String(date.getDate()).padStart(2, '0')
  return `${date.getFullYear()}-${month}-${day} · 无题`
}

// 资料文件夹按父子层级排列，父文件夹始终在子文件夹之前。
export function foldersInTreeOrder(folders: KnowledgeFolder[]): KnowledgeFolder[] {
  const ids = new Set(folders.map(folder => folder.id))
  const children = new Map<string, KnowledgeFolder[]>()
  for (const folder of folders) {
    const parent = folder.parent_id && ids.has(folder.parent_id) ? folder.parent_id : ''
    const siblings = children.get(parent) ?? []
    siblings.push(folder)
    children.set(parent, siblings)
  }
  const ordered: KnowledgeFolder[] = []
  const seen = new Set<string>()
  const visit = (parent: string) => {
    for (const folder of children.get(parent) ?? []) {
      if (seen.has(folder.id)) continue
      seen.add(folder.id)
      ordered.push(folder)
      visit(folder.id)
    }
  }
  visit('')
  for (const folder of folders) {
    if (!seen.has(folder.id)) ordered.push(folder)
  }
  return ordered
}

export interface AnalysisSource {
  entry_id: string
  date: string
  title: string
}

export interface PeriodAnalysis {
  id: string
  start: string
  end: string
  title: string
  body: string
  themes: string[]
  questions: string[]
  sources: AnalysisSource[]
  model: string
  automatic: boolean
  created_at: string
}

export interface AnalysisSettings {
  auto: boolean
  last_run: string | null
  last_status: string | null
  last_error: string | null
}

export interface AnalysisPreview {
  start: string
  end: string
  entry_count: number
  private_count: number
  characters: number
  entries: { date: string; title: string }[]
  estimated_microusd: number
  provider: string | null
  model: string
  configured: boolean
  usage: SummaryUsage | null
}

export interface AnalysisListResult {
  analyses: PeriodAnalysis[]
  settings: AnalysisSettings
}

export function loadPeriodAnalyses(): Promise<AnalysisListResult> {
  return invoke('workspace_period_analysis', { action: 'list' })
}

export function previewPeriodAnalysis(
  start: string,
  end: string,
  profileId?: string | null,
): Promise<AnalysisPreview> {
  return invoke('workspace_period_analysis', {
    action: 'preview',
    data: { start, end, profile_id: profileId ?? null },
  })
}

export function generatePeriodAnalysis(
  start: string,
  end: string,
  profileId?: string | null,
): Promise<{ analysis: PeriodAnalysis }> {
  return invoke('workspace_period_analysis', {
    action: 'generate',
    data: { start, end, profile_id: profileId ?? null },
  })
}

export function saveAnalysisSettings(auto: boolean): Promise<{ settings: AnalysisSettings }> {
  return invoke('workspace_period_analysis', {
    action: 'settings',
    data: { auto },
  })
}

export function deletePeriodAnalysis(id: string): Promise<{ deleted: boolean }> {
  return invoke('workspace_period_analysis', {
    action: 'delete',
    data: { id },
  })
}

export interface EventTimelineNode {
  id: string
  timeline_id: string
  date: string
  title: string
  detail: string
  source_entry_id: string | null
  source_title: string
  source_available: boolean
  created_at: string
}

export interface EventTimeline {
  id: string
  title: string
  summary: string
  start_date: string | null
  end_date: string | null
  node_count: number
  nodes: EventTimelineNode[]
  created_at: string
  updated_at: string
}

export interface TimelineSettings {
  auto: boolean
  last_run: string | null
  last_status: string | null
  last_error: string | null
}

export interface TimelinePreview {
  start: string
  end: string
  entry_count: number
  private_count: number
  existing_timeline_count: number
  characters: number
  entries: { date: string; title: string }[]
  estimated_microusd: number
  provider: string | null
  model: string
  configured: boolean
  usage: SummaryUsage | null
}

export interface TimelineListResult {
  timelines: EventTimeline[]
  settings: TimelineSettings
}

export interface TimelineGenerateResult extends TimelineListResult {
  result: {
    updated_timelines: number
    created_timelines: number
    added_nodes: number
  }
}

export function loadEventTimelines(): Promise<TimelineListResult> {
  return invoke('workspace_timeline', { action: 'list' })
}

export function previewEventTimeline(
  start: string,
  end: string,
  profileId?: string | null,
): Promise<TimelinePreview> {
  return invoke('workspace_timeline', {
    action: 'preview',
    data: { start, end, profile_id: profileId ?? null },
  })
}

export function generateEventTimeline(
  start: string,
  end: string,
  profileId?: string | null,
): Promise<TimelineGenerateResult> {
  return invoke('workspace_timeline', {
    action: 'generate',
    data: { start, end, profile_id: profileId ?? null },
  })
}

export function updateEventTimeline(
  id: string,
  title: string,
  summary: string,
): Promise<{ timeline: EventTimeline | null }> {
  return invoke('workspace_timeline', {
    action: 'update',
    data: { id, title, summary },
  })
}

export function deleteEventTimeline(id: string): Promise<{ deleted: boolean }> {
  return invoke('workspace_timeline', {
    action: 'delete',
    data: { id },
  })
}

export function deleteEventTimelineNode(id: string): Promise<{ deleted: boolean }> {
  return invoke('workspace_timeline', {
    action: 'delete-node',
    data: { id },
  })
}

export function saveTimelineSettings(auto: boolean): Promise<{ settings: TimelineSettings }> {
  return invoke('workspace_timeline', {
    action: 'settings',
    data: { auto },
  })
}
