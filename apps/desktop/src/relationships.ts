import { invoke } from '@tauri-apps/api/core'
import { isWorkspaceError, type EntryKind, type PrivacyLevel, type MemorySource, type MemorySourceRequest } from './workspace'

export const entityKinds = { person: '人物', project: '项目', topic: '主题' } as const
export const itemKinds = { ...entityKinds, note: '笔记', journal: '日记', memory: '记忆' } as const
export const relationTypes = { involves: '涉及', belongs_to: '属于', related: '相关' } as const
export const reverseTypes = { involves: '被涉及', belongs_to: '包含', related: '相关' } as const
export type EntityKind = keyof typeof entityKinds
export type RelationType = keyof typeof relationTypes

export interface EntityDraft {
  name: string
  description: string
  private: boolean
  privacy_level: PrivacyLevel
}

export interface Entity extends EntityDraft {
  id: string
  kind: EntityKind
  archived_at: string | null
  version: number
}

export interface Endpoint {
  kind: 'entry' | 'entity'
  id: string
}

export interface NamedEndpoint extends Endpoint {
  label: string
  item_kind: EntityKind | EntryKind
}

export interface Relation {
  id: string
  from: NamedEndpoint
  to: NamedEndpoint
  type: RelationType
  description: string
  source: MemorySource | null
  private: boolean
  privacy_level: PrivacyLevel
  version: number
}

interface RelationDraft {
  type: RelationType
  description: string
  source: MemorySourceRequest | null
}

type Action = 'entity-list' | 'entity-create' | 'entity-update' | 'entity-archive' | 'entity-restore'
  | 'list' | 'create' | 'update' | 'remove' | 'suggest' | 'decide'

function request<T>(action: Action, data: object): Promise<T> {
  return invoke<T>('workspace_relationship', { action, data })
}

export const listEntities = (query = '', archived = false) =>
  request<Entity[]>('entity-list', { query, archived })

export const createEntity = (kind: EntityKind, draft: EntityDraft) =>
  request<Entity>('entity-create', { kind, ...draft })

export const updateEntity = (entity: Entity, draft: EntityDraft) =>
  request<Entity>('entity-update', { id: entity.id, expected_version: entity.version, ...draft })

export const setEntityArchived = (entity: Entity, archived: boolean) =>
  request<Entity>(archived ? 'entity-archive' : 'entity-restore', { id: entity.id, expected_version: entity.version })

export const listRelations = (endpoint: Endpoint) => request<Relation[]>('list', { endpoint })

export const createRelation = (from: Endpoint, to: Endpoint, draft: RelationDraft) =>
  request<Relation>('create', { from, to, ...draft })

export const updateRelation = (relation: Relation, draft: RelationDraft, reverse: boolean) =>
  request<Relation>('update', { id: relation.id, expected_version: relation.version, reverse, ...draft })

export const removeRelation = (relation: Relation) =>
  request<null>('remove', { id: relation.id, expected_version: relation.version })

export interface RelationSuggestion {
  key: string
  label: string
  target_id: string | null
  item_kind: NamedEndpoint['item_kind']
  type: RelationType
  reason: string
  excerpt: string
  source: MemorySourceRequest
  privacy_level: PrivacyLevel
}

export const suggestRelations = (id: string) =>
  request<{ items: RelationSuggestion[]; more: boolean }>('suggest', { id })

export const decideRelation = (id: string, item: RelationSuggestion, accept: boolean, description: string) =>
  request<{ accepted: boolean }>('decide', { id, key: item.key, type: item.type, description, accept })

export function relationshipError(error: unknown): string {
  const messages: Record<string, string> = {
    SUGGESTION_CHANGED: '原文或对象已变化，请刷新建议并重新核对。',
    RELATION_ENDPOINT_UNAVAILABLE: '条目或实体已不可用，请重新选择。',
    RELATION_TYPE_INVALID: '所选对象不支持这种关系。请检查关系方向和类型。',
    RELATION_SELF_LINK: '无法与自己建立关系。',
    RELATION_DUPLICATE: '这两个对象已有同类关系。',
    RELATION_NOT_FOUND: '关系已不可用，请重新打开后查看。',
    ENTITY_NOT_FOUND: '实体已不可用，请刷新实体列表。',
    VERSION_CONFLICT: '记录发生了变化，请重新打开后再编辑。',
    SOURCE_CHANGED: '原文已更新，请重新选择来源。',
    SOURCE_UNAVAILABLE: '所选来源已不可用。',
    SOURCE_RANGE_INVALID: '请重新选择有效的原文片段。',
    VALIDATION_FAILED: '请检查输入内容和长度。',
  }
  return Object.entries(messages).find(([code]) => isWorkspaceError(error, code))?.[1] ?? '操作未完成，请重试。'
}
