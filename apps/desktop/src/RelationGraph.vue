<script setup lang="ts">
import { computed, onBeforeUnmount, onMounted, ref } from 'vue'
import cytoscape from 'cytoscape'
import {
  itemKinds, listRelations, relationshipError, relationTypes, reverseTypes,
  type Endpoint, type NamedEndpoint, type Relation,
} from './relationships'
import { privacyLabels } from './workspace'

const props = defineProps<{ origin: NamedEndpoint }>()
const emit = defineEmits<{ close: []; open: [item: Endpoint] }>()
const dialog = ref<HTMLDialogElement>()
const canvas = ref<HTMLDivElement>()
let cy: cytoscape.Core | undefined
let observer: ResizeObserver | undefined
const key = (item: Endpoint) => item.kind + ':' + item.id
const originKey = key(props.origin)
const colors = {
  note: '#4676bc', journal: '#b86b2b', memory: '#805ab0',
  person: '#157c73', project: '#bb506d', topic: '#587835',
}
const nodes = ref(new Map<string, NamedEndpoint>([[originKey, props.origin]]))
const edges = ref(new Map<string, Relation>())
const expanded = ref(new Set<string>())
const selected = ref(originKey)
const edgeId = ref('')
const filter = ref('')
const busy = ref(false)
const error = ref('')
const active = computed(() => nodes.value.get(selected.value) ?? props.origin)
const edge = computed(() => edges.value.get(edgeId.value))
const visible = computed(() => [...nodes.value.values()].filter(node =>
  key(node) === originKey || !filter.value || node.item_kind === filter.value,
))
const shownIds = computed(() => new Set(visible.value.map(key)))
const links = computed(() => [...edges.value.values()].filter(link =>
  shownIds.value.has(key(link.from)) && shownIds.value.has(key(link.to)),
))
const neighbors = computed(() => links.value.flatMap(link => {
  const from = key(link.from) === selected.value
  if (!from && key(link.to) !== selected.value) return []
  return [{ link, other: from ? link.to : link.from, label: (from ? relationTypes : reverseTypes)[link.type] }]
}))

function select(node: NamedEndpoint) {
  selected.value = key(node)
  edgeId.value = ''
  cy?.elements().unselect()
  cy?.getElementById(selected.value).select()
}

function inspect(link: Relation) {
  edgeId.value = link.id
  cy?.elements().unselect()
  cy?.getElementById(link.id).select()
}

function draw() {
  if (!cy) return
  if (!shownIds.value.has(selected.value)) selected.value = originKey
  edgeId.value = ''
  const graph = cy
  graph.batch(() => {
    graph.elements().remove()
    graph.add(visible.value.map(node => ({
      data: {
        id: key(node), color: colors[node.item_kind], size: key(node) === originKey ? 39 : 29,
        label: Array.from(node.label).length > 9 ? Array.from(node.label).slice(0, 8).join('') + '…' : node.label,
      },
    })))
    graph.add(links.value.map(link => ({
      data: {
        id: link.id, source: key(link.from), target: key(link.to), label: relationTypes[link.type],
        arrow: link.type === 'related' ? 'none' : 'triangle',
      },
    })))
  })
  graph.layout(visible.value.length < 14
    ? { name: 'breadthfirst', roots: [originKey], circle: true, padding: 36, spacingFactor: 2.1 }
    : { name: 'concentric', padding: 36, minNodeSpacing: 58, concentric: node => node.degree() }).run()
  if (graph.zoom() > 1.5) {
    graph.zoom(1.5)
    graph.center()
  }
  graph.getElementById(selected.value).select()
}

async function expand(reset = false) {
  if (busy.value) return
  const node = reset ? props.origin : active.value
  busy.value = true
  error.value = ''
  try {
    const rows = await listRelations({ kind: node.kind, id: node.id })
    if (!cy) return
    if (reset) {
      nodes.value = new Map([[originKey, props.origin]])
      edges.value.clear()
      expanded.value.clear()
      selected.value = originKey
    }
    for (const row of rows) {
      nodes.value.set(key(row.from), row.from)
      nodes.value.set(key(row.to), row.to)
      edges.value.set(row.id, row)
    }
    expanded.value.add(key(node))
    filter.value = ''
    draw()
  } catch (reason) {
    error.value = relationshipError(reason)
  } finally {
    busy.value = false
  }
}

function fitGraph() {
  if (!cy?.nodes().length) return
  cy.fit(undefined, 36)
  if (cy.zoom() > 1.5) {
    cy.zoom(1.5)
    cy.center()
  }
}

function zoom(scale: number) {
  if (!cy) return
  cy.zoom({ level: cy.zoom() * scale, renderedPosition: { x: cy.width() / 2, y: cy.height() / 2 } })
}

onMounted(() => {
  dialog.value?.showModal()
  if (!canvas.value) return
  cy = cytoscape({
    container: canvas.value, minZoom: .04, maxZoom: 2.2,
    boxSelectionEnabled: false, selectionType: 'single',
    style: [
      { selector: 'node', style: {
        'background-color': 'data(color)', width: 'data(size)', height: 'data(size)',
        label: 'data(label)', 'font-size': 12, 'text-margin-y': 7, 'text-valign': 'bottom',
        color: '#243446', 'text-background-opacity': .9, 'text-background-color': '#f6f8fa',
        'text-background-padding': '2px',
      } },
      { selector: 'edge', style: {
        width: 1.6, 'curve-style': 'bezier', 'line-color': '#889aae', 'target-arrow-color': '#889aae',
        'target-arrow-shape': edge => edge.data('arrow'), label: 'data(label)', 'font-size': 10,
        'text-margin-y': -10,
        'text-background-opacity': 1, 'text-background-color': '#f6f8fa', color: '#526273',
      } },
      { selector: 'node:selected', style: { 'border-color': '#243446', 'border-width': 3, 'border-opacity': 1 } },
      { selector: 'edge:selected', style: { width: 3, 'line-color': '#146b67', 'target-arrow-color': '#146b67' } },
    ],
  })
  cy.on('tap', 'node', event => {
    const item = nodes.value.get(event.target.id())
    if (item) select(item)
  })
  cy.on('tap', 'edge', event => {
    const link = edges.value.get(event.target.id())
    if (link) inspect(link)
  })
  observer = new ResizeObserver(() => {
    cy?.resize()
    fitGraph()
  })
  observer.observe(canvas.value)
  void expand(true)
})

onBeforeUnmount(() => {
  observer?.disconnect()
  cy?.destroy()
  cy = undefined
})
</script>

<template>
  <Teleport to="body">
    <dialog ref="dialog" class="confirmation-dialog graph" aria-labelledby="graph-title" @close="emit('close')">
      <header class="dialog__header">
        <h2 id="graph-title">知识图谱</h2>
        <button class="button" @click="dialog?.close()">关闭图谱</button>
      </header>
      <div class="toolbar">
        <select v-model="filter" aria-label="筛选节点类型" :disabled="busy" @change="draw">
          <option value="">全部类型</option>
          <option v-for="(label, id) in itemKinds" :key="id" :value="id">{{ label }}</option>
        </select>
        <small>{{ visible.length }} 个节点 · {{ links.length }} 条关系{{ filter ? ' · 保留起点' : '' }}</small>
        <button class="button" aria-label="缩小" @click="zoom(.75)">−</button>
        <button class="button" aria-label="放大" @click="zoom(1.3)">＋</button>
        <button class="button" @click="fitGraph">适应窗口</button>
        <button class="button" :disabled="busy" @click="expand(true)">重置图谱</button>
      </div>
      <div class="layout">
        <div class="board">
          <div ref="canvas" class="canvas" aria-label="关联节点与关系连线"></div>
          <div class="legend">
            <span v-for="(label, id) in itemKinds" :key="id"><i :style="{ background: colors[id] }"></i>{{ label }}</span>
          </div>
        </div>
        <aside>
          <p v-if="busy" role="status">正在读取关系…</p>
          <p v-if="error" role="alert">{{ error }}</p>
          <select :value="selected" aria-label="选择图谱节点" @change="select(nodes.get(($event.target as HTMLSelectElement).value)!)">
            <option v-for="node in visible" :key="key(node)" :value="key(node)">
              {{ itemKinds[node.item_kind] }} · {{ node.label }} · {{ node.id.slice(-6) }}
            </option>
          </select>
          <template v-if="edge">
            <h3>{{ edge.from.label }} · {{ relationTypes[edge.type] }} · {{ edge.to.label }}</h3>
            <small>{{ privacyLabels[edge.privacy_level] }}</small>
            <p v-if="edge.description">{{ edge.description }}</p>
            <section v-if="edge.source">
              <strong>{{ edge.source.title }} · 第 {{ edge.source.version }} 版</strong>
              <blockquote v-if="edge.source.excerpt">{{ edge.source.excerpt }}</blockquote>
              <p v-if="edge.source.status === 'changed'">原文已改版</p>
              <p v-if="edge.source.status === 'unavailable'">原文不可用</p>
              <button v-else class="button" @click="emit('open', { kind: 'entry', id: edge.source.entry_id })">打开原文</button>
            </section>
            <button class="button" @click="edgeId = ''">返回节点</button>
          </template>
          <template v-else>
            <h3>{{ active.label }}</h3>
            <div class="actions">
              <button class="button button--primary" :disabled="busy || expanded.has(selected)" @click="expand()">{{ expanded.has(selected) ? '已展开' : '展开关联' }}</button>
              <button class="button" @click="emit('open', active)">打开{{ active.kind === 'entry' ? '条目' : '实体' }}</button>
            </div>
            <p v-if="!busy && !neighbors.length">此节点暂无可见关系。</p>
            <div v-for="row in neighbors" :key="row.link.id" class="neighbor">
              <button class="command-button" @click="select(row.other)">{{ row.other.label }}</button>
              <button class="button" @click="inspect(row.link)">{{ row.label }} · 详情</button>
            </div>
          </template>
        </aside>
      </div>
    </dialog>
  </Teleport>
</template>

<style scoped>
.graph { width: min(68rem, calc(100vw - 2rem)); max-height: 94dvh; overflow: auto; }
.toolbar, .actions, .legend, .neighbor { display: flex; align-items: center; flex-wrap: wrap; gap: .45rem; }
.toolbar { padding: .6rem 1rem; border-bottom: 1px solid var(--line); }
.toolbar small { flex: 1; }
.layout { display: grid; grid-template-columns: minmax(0, 1fr) minmax(14rem, 28%); height: min(65dvh, 42rem); }
.board { display: grid; grid-template-columns: minmax(0, 1fr); grid-template-rows: minmax(0, 1fr) auto; background: #f6f8fa; min-width: 0; }
.canvas { position: relative; min-width: 0; overflow: hidden; min-height: 0; width: 100%; }
.legend { padding: .6rem; color: #415165; font-size: 12px; justify-content: center; gap: .9rem; }
.legend i { display: inline-block; width: .6rem; height: .6rem; border-radius: 50%; margin-right: .3rem; }
aside { padding: .9rem; overflow: auto; border-left: 1px solid var(--line); overflow-wrap: anywhere; }
select { max-width: 100%; padding: .35rem; }
aside select { width: 100%; }
aside h3 { margin: .8rem 0; }
section, .neighbor { margin: .6rem 0; padding: .6rem 0; border-block-start: 1px solid var(--line); }
.neighbor { justify-content: space-between; }
.neighbor .command-button { max-width: 100%; white-space: normal; overflow-wrap: anywhere; height: auto; text-align: left; }
blockquote { margin: .6rem 0; white-space: pre-wrap; }
[role=alert] { color: var(--error); }
@media(max-width: 720px) { .layout { grid-template-columns: minmax(0, 1fr); grid-template-rows: 42dvh auto; height: auto; } }
</style>
