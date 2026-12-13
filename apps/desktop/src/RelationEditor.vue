<script setup lang="ts">
import { computed, ref, watch } from 'vue'
import MemorySources from './MemorySources.vue'
import {
  createEntity, createRelation, entityKinds, itemKinds, listEntities, relationshipError,
  relationTypes, updateRelation, type Endpoint, type Entity, type EntityKind,
  type NamedEndpoint, type Relation, type RelationType,
} from './relationships'
import { privacyLabels, type PrivacyLevel, type EntrySummary, type MemorySource } from './workspace'

const props = defineProps<{ origin: NamedEndpoint; entries: EntrySummary[]; relation: Relation | null }>()
const emit = defineEmits<{ saved: []; cancel: [] }>()

const kind = ref<Endpoint['kind']>('entity')
const target = ref('')
const query = ref('')
const entities = ref<Entity[]>([])
const entitiesError = ref('')
const entitiesLoading = ref(false)
const newKind = ref<EntityKind>('person')
const newName = ref('')
const newPrivacy = ref<PrivacyLevel>('normal')
const creating = ref(false)
const reversed = ref(false)
const type = ref<RelationType>(props.relation?.type ?? 'related')
const description = ref(props.relation?.description ?? '')
const sources = ref<MemorySource[]>(props.relation?.source ? [props.relation.source] : [])
const busy = ref(false)
const error = ref('')
let searchRequest = 0

const available = computed<NamedEndpoint[]>(() => {
  const items: NamedEndpoint[] = kind.value === 'entity'
    ? entities.value.map((entity) => ({ kind: 'entity', id: entity.id, label: entity.name, item_kind: entity.kind }))
    : props.entries.filter((entry) =>
      entry.title.normalize('NFKC').toLocaleLowerCase().includes(query.value.trim().normalize('NFKC').toLocaleLowerCase()),
    ).map((entry) => ({ kind: 'entry', id: entry.id, label: entry.title, item_kind: entry.kind }))
  return items.filter((item) => item.kind !== props.origin.kind || item.id !== props.origin.id)
})
const selected = computed(() => available.value.find((item) => item.id === target.value))
const first = computed(() => props.relation?.from ?? props.origin)
const second = computed(() => props.relation?.to ?? selected.value)
const from = computed(() => reversed.value ? second.value : first.value)
const to = computed(() => reversed.value ? first.value : second.value)
const canSave = computed(() => Boolean(from.value && to.value && allowedTypes.value.includes(type.value)))
const allowedTypes = computed<RelationType[]>(() => {
  const result: RelationType[] = ['related']
  if (from.value?.kind === 'entry' && to.value?.kind === 'entity') result.unshift('involves')
  if (to.value?.item_kind === 'project' || to.value?.item_kind === 'topic') result.unshift('belongs_to')
  return result
})

async function refreshTargets(): Promise<void> {
  const ticket = ++searchRequest
  entitiesError.value = ''
  if (kind.value !== 'entity' || props.relation) {
    entitiesLoading.value = false
    return
  }
  entitiesLoading.value = true
  try {
    const result = await listEntities(query.value)
    if (ticket === searchRequest) entities.value = result
  } catch (reason) {
    if (ticket === searchRequest) {
      entities.value = []
      entitiesError.value = relationshipError(reason)
    }
  } finally {
    if (ticket === searchRequest) entitiesLoading.value = false
  }
}

watch([kind, query], () => {
  target.value = ''
  void refreshTargets()
}, { immediate: true })
watch(allowedTypes, (types) => {
  if (!types.includes(type.value)) type.value = 'related'
})

async function addEntity(): Promise<void> {
  if (busy.value || !newName.value.trim()) return
  busy.value = true
  error.value = ''
  try {
    const entity = await createEntity(newKind.value, {
      name: newName.value.trim(), description: '',
      private: newPrivacy.value !== 'normal', privacy_level: newPrivacy.value,
    })
    query.value = entity.name
    await refreshTargets()
    if (!entities.value.some((item) => item.id === entity.id)) entities.value = [entity, ...entities.value]
    target.value = entity.id
    creating.value = false
    newName.value = ''
    newPrivacy.value = 'normal'
  } catch (reason) {
    error.value = relationshipError(reason)
  } finally {
    busy.value = false
  }
}

async function save(): Promise<void> {
  if (busy.value || !from.value || !to.value || !canSave.value) return
  busy.value = true
  error.value = ''
  try {
    const evidence = sources.value[0]
    const source = evidence
      ? { entry_id: evidence.entry_id, version: evidence.version, start: evidence.start, end: evidence.end }
      : null
    const data = { type: type.value, description: description.value.trim(), source }
    if (props.relation) {
      await updateRelation(props.relation, data, reversed.value)
    } else {
      await createRelation({ kind: from.value.kind, id: from.value.id }, { kind: to.value.kind, id: to.value.id }, data)
    }
    emit('saved')
  } catch (reason) {
    error.value = relationshipError(reason)
  } finally {
    busy.value = false
  }
}
</script>

<template>
  <form class="relation-form" @submit.prevent="save">
    <fieldset :disabled="busy">
      <legend>{{ relation ? '编辑关系' : '添加关系' }}</legend>
      <template v-if="!relation">
        <div class="relation-fields">
          <label>对象
            <select v-model="kind" @change="creating = false">
              <option value="entity">实体</option>
              <option value="entry">条目</option>
            </select>
          </label>
          <label>查找对象
            <input v-model="query" type="search" maxlength="150" :placeholder="kind === 'entity' ? '按名称' : '按标题'" />
          </label>
        </div>
        <label>选择对象
          <select v-model="target" :disabled="entitiesLoading">
            <option value="">{{ entitiesLoading ? '正在查找…' : '请选择' }}</option>
            <option v-for="item in available" :key="item.id" :value="item.id">
              {{ item.label }}（{{ itemKinds[item.item_kind] }} · {{ item.id.slice(-8) }}）
            </option>
          </select>
        </label>
        <div v-if="entitiesError" class="relation-status" role="alert">
          {{ entitiesError }} <button type="button" class="button" @click="refreshTargets">重试</button>
        </div>
        <button v-if="kind === 'entity' && !creating" type="button" class="button" @click="creating = true">新建并选用实体…</button>
        <fieldset v-if="creating" class="inline-entity">
          <legend>新建实体</legend>
          <label>类别
            <select v-model="newKind">
              <option v-for="(label, key) in entityKinds" :key="key" :value="key">{{ label }}</option>
            </select>
          </label>
          <label>隐私等级
            <select v-model="newPrivacy">
              <option v-for="(label, level) in privacyLabels" :key="level" :value="level">{{ label }}</option>
            </select>
          </label>
          <label>实体名称 <input v-model="newName" maxlength="150" @keydown.enter.prevent="addEntity" /></label>
          <button type="button" class="button" :disabled="!newName.trim()" @click="addEntity">创建并选用</button>
          <button type="button" class="button" @click="creating = false">取消新建</button>
        </fieldset>
      </template>
      <div class="relation-fields">
        <label>关系类型
          <select v-model="type">
            <option v-for="key in allowedTypes" :key="key" :value="key">{{ relationTypes[key] }}</option>
          </select>
        </label>
        <button type="button" class="button" :disabled="!second" @click="reversed = !reversed">交换方向</button>
      </div>
      <p v-if="from && to" class="relation-direction">{{ from.label }} — {{ relationTypes[type] }} → {{ to.label }}</p>
      <label>关系说明
        <textarea v-model="description" rows="2" maxlength="2000"></textarea>
      </label>
      <MemorySources v-model="sources" :entries="entries" :disabled="busy" single />
      <p v-if="error" class="relation-status" role="alert">{{ error }}</p>
      <div class="relation-fields">
        <button class="button button--primary" type="submit" :disabled="!canSave || creating">保存关系</button>
        <button class="button" type="button" @click="emit('cancel')">取消</button>
      </div>
    </fieldset>
  </form>
</template>
