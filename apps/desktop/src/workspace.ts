import { invoke } from '@tauri-apps/api/core'

export type EntryKind = 'note' | 'journal'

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
