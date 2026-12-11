import { invoke } from '@tauri-apps/api/core'

export type EntryKind = 'note' | 'journal' | 'memory'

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
  nature: MemoryNature
  locked: boolean
  sources: MemorySource[]
}

export interface MemorySnapshot extends Omit<EntryWriteData, 'kind'> {
  nature: MemoryNature
  sources: MemorySource[]
}

export interface EntrySummary {
  id: string
  kind: EntryKind
  title: string
  event_date: string | null
  category: string | null
  tags: string[]
  private: boolean
  created_at: string
  updated_at: string
  deleted_at: string | null
  version: number
}

export interface Entry extends EntrySummary {
  body: string
  memory?: MemoryDetails
}

export interface EntrySearchQuery {
  q: string
  kind: EntryKind | null
  date_from: string | null
  date_to: string | null
  tag: string | null
  offset: number
}

export interface EntrySearchResult extends EntrySummary {
  snippet: string
}

export interface EntrySearchPage {
  results: EntrySearchResult[]
  next_offset: number | null
}

export interface TimelineQuery {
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
  event_date: string | null
  category: string | null
  tags: string[]
  private: boolean
}

export interface EntryUpdateData extends EntryWriteData {
  expected_version: number
}

export interface MemoryWriteData extends EntryWriteData {
  kind: 'memory'
  nature: MemoryNature
  sources: MemorySourceRequest[]
}

interface MemoryRevisionSummary {
  version: number
  saved_at: string
}

interface MemoryRevision extends MemoryRevisionSummary {
  snapshot: MemorySnapshot
}

export type SummaryMode = 'simulation' | 'deepseek'

/**
 * Amounts are integer drill points for `simulation` and integer micro-USD for
 * `deepseek`; the two modes use separate ledgers.
 */
export interface SummaryUsage {
  month: string
  monthly_limit: number
  spent: number
  reserved: number
  available: number
  mode?: SummaryMode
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
  estimated_points: number
  usage: SummaryUsage
  mode: SummaryMode
  endpoint?: string | null
}

export interface SummaryResult {
  text: string
  source: MemorySource
  usage: SummaryUsage
  mode: SummaryMode
  token_usage?: SummaryTokenUsage | null
}

export function createMemory(data: MemoryWriteData): Promise<Entry> {
  return invoke('workspace_memory', { action: 'create', data })
}

export function updateMemory(id: string, data: MemoryWriteData & { expected_version: number }): Promise<Entry> {
  return invoke('workspace_memory', { action: 'update', id, data })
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
): Promise<SummaryUsage> {
  return invoke<SummaryUsage>('workspace_summary', {
    action: 'budget',
    data: { monthly_limit: monthlyLimit, mode },
  })
}

export function summaryPreview(
  entryId: string,
  version: number,
  mode: SummaryMode = 'simulation',
): Promise<SummaryPreview> {
  return invoke<SummaryPreview>('workspace_summary', {
    action: 'preview',
    data: { entry_id: entryId, version, mode },
  })
}

export function summaryGenerate(previewId: string): Promise<SummaryResult> {
  return invoke<SummaryResult>('workspace_summary', {
    action: 'generate',
    data: { preview_id: previewId },
  })
}

export interface CandidatePreview {
  preview_id: string | null
  source: MemorySource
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

export function memoryCandidatePreview(
  entryId: string,
  version: number,
  start: number,
  end: number,
): Promise<CandidatePreview> {
  return invoke<CandidatePreview>('workspace_memory_candidate', {
    action: 'preview',
    data: { entry_id: entryId, version, start, end },
  })
}

export function memoryCandidateGenerate(previewId: string): Promise<CandidateResult> {
  return invoke<CandidateResult>('workspace_memory_candidate', {
    action: 'generate',
    data: { preview_id: previewId },
  })
}

export interface QuestionSource {
  id: string
  entry_id: string
  title: string
  version: number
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
}

export function questionPreview(question: string, keywords: string): Promise<QuestionPreview> {
  return invoke<QuestionPreview>('workspace_questions', {
    action: 'preview',
    data: { question, keywords },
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

export function importEntries(): Promise<ImportOutcome[] | null> {
  return invoke<ImportOutcome[] | null>('workspace_import', {})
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
): Promise<BackupOutcome | null> {
  return invoke<BackupOutcome | null>('workspace_backup', {
    include_private: includePrivate,
  })
}

export function restoreWorkspaceBackup(): Promise<BackupOutcome | null> {
  return invoke<BackupOutcome | null>('workspace_restore_backup', {})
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
