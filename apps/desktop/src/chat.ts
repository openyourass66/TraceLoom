import { invoke } from '@tauri-apps/api/core'
import type {
  Entry,
  QuestionParagraph,
  QuestionSource,
  SummaryUsage,
} from './workspace'

/**
 * Conversation modes never share threads: plain chat only sends the question
 * and optional plain history, while library chat may additionally cite normal
 * library excerpts.
 */
export type ChatMode = 'plain' | 'library'

export interface ChatThreadSummary {
  id: string
  mode: ChatMode
  title: string
  updated_at: string
  count: number
}

export interface ChatContextTurn {
  question: string
  answer: string
}

export interface ChatTurn {
  question: string
  answer: string
  model: string
  created_at: string
  sources: QuestionSource[]
  paragraphs: QuestionParagraph[]
  blocked: boolean
}

export interface ChatThread {
  id: string
  mode: ChatMode
  turns: ChatTurn[]
}

export interface ChatPreview {
  preview_id: string | null
  question: string
  model: string
  provider: string
  endpoint: string
  estimated_points: number
  usage: SummaryUsage | null
  configured: boolean
  sources: QuestionSource[]
  context: ChatContextTurn[]
}

export interface ChatPreviewRequest {
  mode: ChatMode
  id?: string
  question: string
  keywords?: string
  kind?: 'journal' | 'note'
  entry_id?: string
  /** Opt in to the provider-side web search; off by default. */
  web?: boolean
  profile_id?: string
  history: boolean
  /** Optional opt-out; the backend redacts outbound text by default. */
  redact?: boolean
}

function invokeChat<T>(data: Record<string, unknown>): Promise<T> {
  return invoke<T>('workspace_questions', { action: 'chat', data })
}

export function chatList(): Promise<{ threads: ChatThreadSummary[] }> {
  return invokeChat({ op: 'list' })
}

export function chatRead(id: string): Promise<ChatThread> {
  return invokeChat({ op: 'read', id })
}

export function chatDelete(id: string): Promise<{ ok: true }> {
  return invokeChat({ op: 'delete', id })
}

export function chatPreview(request: ChatPreviewRequest): Promise<ChatPreview> {
  return invokeChat({
    op: 'preview',
    mode: request.mode,
    ...(request.id === undefined ? {} : { id: request.id }),
    question: request.question,
    ...(request.kind === undefined ? {} : { kind: request.kind }),
    ...(request.entry_id === undefined ? {} : { entry_id: request.entry_id }),
    ...(request.web ? { web: true } : {}),
    ...(request.keywords === undefined ? {} : { keywords: request.keywords }),
    ...(request.profile_id === undefined ? {} : { profile_id: request.profile_id }),
    ...(request.redact === undefined ? {} : { redact: request.redact }),
    history: request.history,
  })
}

export function chatCancel(previewId: string): Promise<{ ok: true }> {
  return invokeChat({ op: 'cancel', preview_id: previewId })
}

export function chatGenerate(
  previewId: string,
  sourceIds: string[],
  stream: boolean,
): Promise<ChatThread> {
  return invokeChat({
    op: 'generate',
    preview_id: previewId,
    source_ids: sourceIds,
    stream,
  })
}

export function chatProgress(previewId: string): Promise<{ text: string }> {
  return invokeChat({ op: 'progress', preview_id: previewId })
}

/**
 * Save one stored turn as a private note. The backend rebuilds title and body
 * from the authoritative thread and inherits all source links itself.
 */
export function chatSaveNote(id: string, index: number): Promise<Entry> {
  return invokeChat({ op: 'save_note', id, index })
}
