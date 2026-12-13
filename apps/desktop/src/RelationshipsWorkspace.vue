<script setup lang="ts">
import { useWorkspacePage } from './workspacePage'
import { computed, defineAsyncComponent, onBeforeUnmount, onMounted, ref } from 'vue'
import RelationEditor from './RelationEditor.vue'
import RelationSuggestions from './RelationSuggestions.vue'
import {
  createEntity, entityKinds, itemKinds, listEntities, listRelations, relationshipError, relationTypes,
  removeRelation, reverseTypes, setEntityArchived, updateEntity, type Endpoint, type Entity,
  type EntityKind, type NamedEndpoint, type Relation,
} from './relationships'
import { privacyLabels, type PrivacyLevel, type EntrySummary } from './workspace'

const RelationGraph = defineAsyncComponent(() => import('./RelationGraph.vue'))
const graphOpen = ref(false)
const props = defineProps<{ entry: NamedEndpoint | null; entries: EntrySummary[]; initialEntity?: string }>()
const emit = defineEmits<{ close: []; openEntry: [id: string] }>()

const showPage = useWorkspacePage('graph')
const dialog = ref<HTMLDialogElement | null>(null)
const entities = ref<Entity[]>([])
const entity = ref<Entity | null>(null)
const query = ref('')
const archived = ref(false)
const entityLoading = ref(false)
const relationLoading = ref(false)
const busy = ref(false)
const listError = ref('')
const detailError = ref('')
const relations = ref<Relation[]>([])
const relationForm = ref<'create' | 'update' | null>(null)
const editingRelation = ref<Relation | null>(null)
const pendingRemove = ref<string | null>(null)
const entityForm = ref<'create' | 'update' | null>(null)
const entityKind = ref<EntityKind>('person')
const entityName = ref('')
const entityDescription = ref('')
const entityPrivacy = ref<PrivacyLevel>('normal')
let entityRequest = 0
let relationRequest = 0

const endpoint = computed<NamedEndpoint | null>(() => entity.value
  ? { kind: 'entity', id: entity.value.id, label: entity.value.name, item_kind: entity.value.kind }
  : props.entry)

function matches(a: Endpoint, b: Endpoint | null): boolean {
  return a.kind === b?.kind && a.id === b.id
}

const rows = computed(() => relations.value.map((relation) => {
  const forward = matches(relation.from, endpoint.value)
  return {
    relation,
    other: forward ? relation.to : relation.from,
    label: (forward ? relationTypes : reverseTypes)[relation.type],
  }
}))

async function loadEntities(): Promise<void> {
  const ticket = ++entityRequest
  listError.value = ''
  entityLoading.value = true
  try {
    const results = await listEntities(query.value, archived.value)
    if (ticket === entityRequest) entities.value = results
  } catch (reason) {
    if (ticket === entityRequest) {
      listError.value = relationshipError(reason)
      entities.value = []
    }
  } finally {
    if (ticket === entityRequest) entityLoading.value = false
  }
}

async function loadRelations(): Promise<void> {
  const ticket = ++relationRequest
  relations.value = []
  detailError.value = ''
  relationLoading.value = Boolean(endpoint.value && !entity.value?.archived_at)
  if (!endpoint.value || entity.value?.archived_at) return
  try {
    const result = await listRelations({ kind: endpoint.value.kind, id: endpoint.value.id })
    if (ticket === relationRequest) relations.value = result
  } catch (reason) {
    if (ticket === relationRequest) detailError.value = relationshipError(reason)
  } finally {
    if (ticket === relationRequest) relationLoading.value = false
  }
}

function selectEntity(item: Entity | null): void {
  entity.value = item
  entityForm.value = null
  relationForm.value = null
  pendingRemove.value = null
  void loadRelations()
}

function switchArchive(value: boolean): void {
  archived.value = value
  selectEntity(null)
  void loadEntities()
}

async function navigate(other: Endpoint): Promise<void> {
  if (other.kind === 'entry') {
    dialog.value?.close()
    emit('openEntry', other.id)
    return
  }
  busy.value = true
  detailError.value = ''
  try {
    const item = (await listEntities()).find((value) => value.id === other.id)
    if (!item) {
      detailError.value = '实体已不可用，请刷新后重试。'
      return
    }
    if (!props.entry) {
      query.value = ''
      archived.value = false
      void loadEntities()
    }
    selectEntity(item)
  } catch (reason) {
    detailError.value = relationshipError(reason)
  } finally {
    busy.value = false
  }
}

function startEntityForm(mode: 'create' | 'update'): void {
  const item = mode === 'update' ? entity.value : null
  entityKind.value = item?.kind ?? 'person'
  entityName.value = item?.name ?? ''
  entityDescription.value = item?.description ?? ''
  entityPrivacy.value = item?.privacy_level ?? (item?.private ? 'local_only' : 'normal')
  detailError.value = ''
  entityForm.value = mode
}

async function saveEntity(): Promise<void> {
  if (busy.value || !entityName.value.trim()) return
  busy.value = true
  detailError.value = ''
  try {
    const data = { name: entityName.value.trim(), description: entityDescription.value.trim(), private: entityPrivacy.value !== 'normal', privacy_level: entityPrivacy.value }
    const item = entityForm.value === 'update' && entity.value
      ? await updateEntity(entity.value, data)
      : await createEntity(entityKind.value, data)
    selectEntity(item)
    if (!props.entry) {
      query.value = ''
      archived.value = Boolean(item.archived_at)
      await loadEntities()
    }
  } catch (reason) {
    detailError.value = relationshipError(reason)
  } finally {
    busy.value = false
  }
}

async function toggleArchive(item: Entity): Promise<void> {
  busy.value = true
  detailError.value = ''
  try {
    const updated = await setEntityArchived(item, !item.archived_at)
    selectEntity(updated)
    if (!props.entry) {
      query.value = ''
      archived.value = Boolean(updated.archived_at)
      await loadEntities()
    }
  } catch (reason) {
    detailError.value = relationshipError(reason)
  } finally {
    busy.value = false
  }
}

function editRelation(relation: Relation | null): void {
  editingRelation.value = relation
  relationForm.value = relation ? 'update' : 'create'
  pendingRemove.value = null
}

async function confirmRemove(relation: Relation): Promise<void> {
  busy.value = true
  detailError.value = ''
  try {
    await removeRelation(relation)
    pendingRemove.value = null
    await loadRelations()
  } catch (reason) {
    detailError.value = relationshipError(reason)
  } finally {
    busy.value = false
  }
}

onMounted(() => {
  showPage(dialog.value)
  if (props.entry) void loadRelations()
  else void loadEntities().then(() => {
    if (props.initialEntity) void navigate({ kind: 'entity', id: props.initialEntity })
  })
})
onBeforeUnmount(() => {
  entityRequest += 1
  relationRequest += 1
})
</script>

<template>
  <Teleport to="body">
    <dialog ref="dialog" class="confirmation-dialog relationship-dialog" :class="{ 'relationship-dialog--entry': entry }" :aria-label="entry ? '条目关系' : '实体'" @close="emit('close')">
      <header class="dialog__header">
        <h2>{{ entry ? '条目关系' : '实体' }}</h2>
        <button type="button" class="button" @click="dialog?.close()">关闭</button>
      </header>
      <div class="relationships-body" :class="{ 'relationships-body--entities': !entry }">
        <aside v-if="!entry" class="entity-list" aria-label="实体列表" :aria-busy="entityLoading">
          <div class="relationship-actions" role="group" aria-label="实体状态">
            <button type="button" class="button" :aria-pressed="!archived" :disabled="busy || !!entityForm || !!relationForm" @click="switchArchive(false)">活动</button>
            <button type="button" class="button" :aria-pressed="archived" :disabled="busy || !!entityForm || !!relationForm" @click="switchArchive(true)">已归档</button>
          </div>
          <form role="search" class="entity-search" @submit.prevent="loadEntities">
            <input v-model="query" autofocus type="search" maxlength="150" aria-label="按实体名称搜索" placeholder="按名称搜索" />
            <button class="button" type="submit">搜索</button>
          </form>
          <button v-if="!archived" type="button" class="button" :disabled="busy || !!entityForm || !!relationForm" @click="startEntityForm('create')">新建实体</button>
          <p v-if="listError" class="relation-status" role="alert">{{ listError }}</p>
          <p v-else-if="!entities.length && !entityLoading" class="relationship-muted">没有匹配的实体。</p>
          <ul>
            <li v-for="item in entities" :key="item.id">
              <button class="entity-row" type="button" :aria-current="entity?.id === item.id ? 'true' : undefined" :disabled="busy || !!entityForm || !!relationForm" @click="selectEntity(item)">
                <span>{{ item.name }}</span>
                <small>{{ entityKinds[item.kind] }} · {{ item.id.slice(-8) }}{{ ' · ' + privacyLabels[item.privacy_level] }}</small>
              </button>
            </li>
          </ul>
        </aside>
        <section class="relationship-detail" aria-label="关系详情">
          <button v-if="entry && entity" type="button" class="button" :disabled="busy || !!entityForm || !!relationForm" @click="selectEntity(null)">返回条目关系</button>
          <form v-if="entityForm" class="relation-form" @submit.prevent="saveEntity">
            <fieldset :disabled="busy">
              <legend>{{ entityForm === 'create' ? '新建实体' : '编辑实体' }}</legend>
              <label v-if="entityForm === 'create'">类别
                <select v-model="entityKind">
                  <option v-for="(label, key) in entityKinds" :key="key" :value="key">{{ label }}</option>
                </select>
              </label>
              <label>名称 <input v-model="entityName" required maxlength="150" /></label>
              <label>说明 <textarea v-model="entityDescription" rows="3" maxlength="2000"></textarea></label>
              <label>隐私等级
                <select v-model="entityPrivacy">
                  <option v-for="(label, level) in privacyLabels" :key="level" :value="level">{{ label }}</option>
                </select>
              </label>
              <div class="relationship-actions">
                <button type="submit" class="button button--primary" :disabled="!entityName.trim()">保存实体</button>
                <button type="button" class="button" @click="entityForm = null; detailError = ''">取消</button>
              </div>
            </fieldset>
          </form>
          <template v-else-if="endpoint">
            <div class="relationship-heading">
              <div>
                <h3>{{ endpoint.label }}</h3>
                <span class="relationship-muted">{{ itemKinds[endpoint.item_kind] }}{{ entity?.archived_at ? ' · 已归档' : '' }}{{ entity ? ' · ' + privacyLabels[entity.privacy_level] : '' }}</span>
              </div>
              <div v-if="entity" class="relationship-actions">
                <button type="button" class="button" :disabled="busy || !!relationForm" @click="startEntityForm('update')">编辑实体</button>
                <button type="button" class="button" :disabled="busy || !!relationForm" @click="toggleArchive(entity)">{{ entity.archived_at ? '恢复实体' : '归档实体' }}</button>
              </div>
            </div>
            <p v-if="entity?.description" class="relationship-description">{{ entity.description }}</p>
            <template v-if="!entity?.archived_at">
              <RelationEditor
                v-if="relationForm"
                :origin="endpoint"
                :entries="entries"
                :relation="editingRelation"
                @saved="relationForm = null; loadRelations()"
                @cancel="relationForm = null"
              />
              <template v-else>
                <RelationSuggestions
                  v-if="endpoint.item_kind === 'journal' || endpoint.item_kind === 'note'"
                  :key="endpoint.id" :id="endpoint.id" :reading="relationLoading"
                  @accepted="loadRelations" />
                <RelationGraph
                  v-if="graphOpen" :origin="endpoint" @close="graphOpen = false"
                  @open="graphOpen = false; navigate($event)" />
                <div class="relationship-heading relationship-heading--list">
                  <strong>关系</strong>
                  <button type="button" class="button" :disabled="busy || relationLoading" @click="graphOpen = true">知识图谱</button>
                  <button type="button" class="button" :disabled="busy || relationLoading" @click="editRelation(null)">添加关系</button>
                </div>
                <p v-if="relationLoading" role="status">正在读取关系…</p>
                <p v-else-if="!rows.length && !detailError" class="relationship-muted">暂无关系。</p>
                <ul class="relation-list">
                  <li v-for="{ relation, other, label } in rows" :key="relation.id">
                    <div class="relationship-heading">
                      <div class="relation-object">
                        <span>{{ label }}</span>
                        <button class="relationship-link" type="button" :disabled="busy" @click="navigate(other)">{{ other.label }}</button>
                        <small>{{ itemKinds[other.item_kind] }} · 关系隐私等级为{{ privacyLabels[relation.privacy_level] }}</small>
                      </div>
                      <div class="relationship-actions">
                        <button type="button" class="button" :disabled="busy" @click="editRelation(relation)">编辑</button>
                        <button type="button" class="button" :disabled="busy" @click="pendingRemove = relation.id">解除…</button>
                      </div>
                    </div>
                    <p v-if="relation.description" class="relationship-description">{{ relation.description }}</p>
                    <div v-if="relation.source" class="relationship-source">
                      <div class="relationship-actions">
                        <span>来源 · {{ relation.source.title }} · 版本 {{ relation.source.version }}</span>
                        <button v-if="relation.source.status !== 'unavailable'" type="button" class="relationship-link" :disabled="busy" @click="navigate({ kind: 'entry', id: relation.source.entry_id })">打开原文</button>
                      </div>
                      <p v-if="relation.source.status === 'changed'" class="relation-status">原文已更新，请核对来源。</p>
                      <p v-if="relation.source.status === 'unavailable'" class="relation-status">来源不可用。</p>
                      <blockquote v-if="relation.source.excerpt">{{ relation.source.excerpt }}</blockquote>
                    </div>
                    <div v-if="pendingRemove === relation.id" class="relationship-actions" role="group" aria-label="确认解除关系">
                      <span>解除这条关系？</span>
                      <button type="button" class="button" :disabled="busy" @click="confirmRemove(relation)">确认解除</button>
                      <button type="button" class="button" :disabled="busy" @click="pendingRemove = null">取消</button>
                    </div>
                  </li>
                </ul>
              </template>
            </template>
          </template>
          <p v-else class="relationship-muted">选择一个实体查看资料和关系。</p>
          <p v-if="detailError" class="relation-status" role="alert">{{ detailError }}</p>
        </section>
      </div>
    </dialog>
  </Teleport>
</template>

<style>
.confirmation-dialog.relationship-dialog {
  width: min(850px, calc(100vw - 2rem));
  max-height: calc(100dvh - 2rem);
}
.confirmation-dialog.relationship-dialog--entry { width: min(680px, calc(100vw - 2rem)); }
.relationships-body {
  max-height: calc(100dvh - 6rem);
  overflow: auto;
}
.relationships-body--entities {
  display: grid;
  grid-template-columns: minmax(12rem, 30%) minmax(0, 1fr);
}
.entity-list, .relationship-detail { padding: 1rem; min-width: 0; }
.entity-list { border-inline-end: 1px solid var(--line); background: var(--sidebar); }
.entity-list ul, .relation-list { list-style: none; padding: 0; margin: .65rem 0 0; }
.entity-search, .relationship-actions, .relationship-heading, .relation-fields {
  display: flex;
  gap: .5rem;
  align-items: center;
  flex-wrap: wrap;
}
.entity-search { margin: .65rem 0; }
.entity-search input { flex: 1 1 5rem; min-width: 0; }
.entity-row {
  display: grid;
  gap: .2rem;
  width: 100%;
  text-align: left;
  background: transparent;
  border: 1px solid transparent;
  padding: .5rem .55rem;
  border-radius: 4px;
  overflow-wrap: anywhere;
}
.entity-row[aria-current], .entity-row:hover, .entity-list button[aria-pressed="true"] {
  border-color: var(--line);
  background: var(--active);
}
.entity-row small, .relationship-muted, .relation-object small { color: var(--muted); }
.relationship-heading { justify-content: space-between; }
.relationship-heading h3 { margin: .2rem 0; overflow-wrap: anywhere; }
.relationship-heading--list { border-bottom: 1px solid var(--line); padding: .65rem 0; margin-top: .6rem; }
.relationship-description, .relation-direction { white-space: pre-wrap; overflow-wrap: anywhere; }
.relation-list > li { border-bottom: 1px solid var(--line); padding: .65rem 0; }
.relation-object { display: flex; align-items: baseline; gap: .45rem; flex-wrap: wrap; min-width: 0; }
.relationship-link {
  background: transparent;
  border: 0;
  color: var(--accent);
  padding: .15rem;
  text-align: left;
  text-decoration: underline;
  overflow-wrap: anywhere;
}
.relationship-source { margin: .45rem 0; overflow-wrap: anywhere; }
.relationship-source blockquote { margin: .35rem 0; border-inline-start: 2px solid var(--line); padding-inline-start: .6rem; white-space: pre-wrap; }
.relation-status { color: var(--error); }
.relation-form fieldset { display: grid; gap: .65rem; border: 1px solid var(--line); margin: .6rem 0 0; padding: .75rem; min-width: 0; }
.relation-form label { display: grid; gap: .2rem; min-width: 0; }
.relation-form label.relationship-check { display: flex; }
.relation-form select { max-width: 100%; }
.relation-form .relation-fields label { flex: 1 1 9rem; }
.relation-form .relation-fields { align-items: end; }
.entity-search input, .relation-form :is(input:not([type=checkbox]), select, textarea) { padding: .4rem; }
.relation-form .memory-sources { margin-top: 0; }
@media (max-width: 600px) {
  .relationships-body--entities { display: block; }
  .entity-list { border-inline-end: 0; border-bottom: 1px solid var(--line); }
  .entity-list ul { max-height: 10rem; overflow: auto; }
}
</style>
