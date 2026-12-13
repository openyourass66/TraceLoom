<script setup lang="ts">
import { useWorkspacePage } from './workspacePage'
import { computed, defineAsyncComponent, onBeforeUnmount, onMounted, ref } from 'vue'
import cytoscape from 'cytoscape'
import {
  itemKinds, listRelations, relationshipError, relationTypes, reverseTypes,
  type Endpoint, type NamedEndpoint, type Relation,
} from './relationships'
import { privacyLabels } from './workspace'

const props = withDefaults(defineProps<{ origin: NamedEndpoint; hideTimeline?: boolean }>(), {
  hideTimeline: false,
})
const emit = defineEmits<{ close: []; open: [item: Endpoint] }>()
const TimelineWorkspace = defineAsyncComponent(() => import('./TimelineWorkspace.vue'))
const showPage = useWorkspacePage('graph')
const dialog = ref<HTMLDialogElement>()
const canvas = ref<HTMLDivElement>()
let cy: cytoscape.Core | undefined
let observer: ResizeObserver | undefined
let edgeFlowFrame: number | undefined
let lastEdgeFlowTick = 0
const reduceMotion = window.matchMedia('(prefers-reduced-motion: reduce)')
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
const timelineOrigin = ref<NamedEndpoint | null>(null)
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

function setFilter(value: string) {
  filter.value = value
  draw()
}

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
        id: key(node), color: colors[node.item_kind], size: Math.max(72, Math.min(9, Array.from(node.label).length) * 14 + 32),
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

function openTimeline() {
  if (active.value.kind === 'entity') timelineOrigin.value = active.value
}

function openTimelineEntry(id: string) {
  timelineOrigin.value = null
  dialog.value?.close()
  emit('open', { kind: 'entry', id })
}

function graphStyle(): cytoscape.StylesheetJson {
  const theme = getComputedStyle(document.documentElement)
  const color = (key: string) => theme.getPropertyValue(key).trim()
  const text = color('--text').startsWith('#') ? color('--text') : color('--ink')
  const muted = color('--muted').startsWith('#') ? color('--muted') : '#596170'
  const surface = color('--surface')
  const accent = color('--accent')
  const onAccent = color('--on-accent')
  return [
    { selector: 'node', style: {
      shape: 'round-rectangle', 'background-color': surface, width: 'data(size)', height: 38,
      label: 'data(label)', 'font-size': 13, 'text-valign': 'center', 'text-halign': 'center',
      'border-width': 1.2, 'border-color': 'data(color)', color: text,
    } },
    { selector: 'edge', style: {
      width: 1.6, 'curve-style': 'bezier', 'line-color': muted, 'target-arrow-color': muted,
      'target-arrow-shape': edge => edge.data('arrow'), label: 'data(label)', 'font-size': 10,
      'line-style': 'dashed', 'line-dash-pattern': [8, 5], 'line-dash-offset': 0,
      'text-margin-y': -10,
      'text-background-opacity': 1, 'text-background-color': surface, color: muted,
    } },
    { selector: 'node:selected', style: { 'border-color': accent, 'background-color': accent, color: onAccent, 'border-width': 2 } },
    { selector: 'edge:selected', style: { width: 3, 'line-color': accent, 'target-arrow-color': accent } },
  ]
}

const themeObserver = new MutationObserver(() => {
  cy?.style().fromJson(graphStyle()).update()
  syncEdgeMotion()
})

function edgeMotionReduced(): boolean {
  return reduceMotion.matches || document.documentElement.dataset.motion === 'reduce'
}

function stopEdgeFlow(): void {
  if (edgeFlowFrame !== undefined) cancelAnimationFrame(edgeFlowFrame)
  edgeFlowFrame = undefined
  lastEdgeFlowTick = 0
  cy?.edges().style('line-dash-offset', 0)
}

function animateEdges(time: number): void {
  if (!cy || edgeMotionReduced()) {
    stopEdgeFlow()
    return
  }
  if (time - lastEdgeFlowTick >= 55) {
    lastEdgeFlowTick = time
    cy.edges().style('line-dash-offset', -((time / 9000) * 52) % 52)
  }
  edgeFlowFrame = requestAnimationFrame(animateEdges)
}

function syncEdgeMotion(): void {
  if (edgeMotionReduced()) stopEdgeFlow()
  else if (edgeFlowFrame === undefined) edgeFlowFrame = requestAnimationFrame(animateEdges)
}

function handleReducedMotion(): void {
  syncEdgeMotion()
}

onMounted(() => {
  themeObserver.observe(document.documentElement, {
    attributes: true,
    attributeFilter: ['data-mode', 'data-palette', 'data-motion'],
  })
  showPage(dialog.value)
  if (!canvas.value) return
  cy = cytoscape({
    container: canvas.value, minZoom: .04, maxZoom: 2.2,
    boxSelectionEnabled: false, selectionType: 'single',
    style: graphStyle(),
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
  syncEdgeMotion()
  reduceMotion.addEventListener('change', handleReducedMotion)
})

onBeforeUnmount(() => {
  themeObserver.disconnect()
  reduceMotion.removeEventListener('change', handleReducedMotion)
  observer?.disconnect()
  stopEdgeFlow()
  cy?.destroy()
  cy = undefined
})
</script>

<template>
  <Teleport to="body">
    <dialog ref="dialog" class="confirmation-dialog graph" aria-labelledby="graph-title" @close="emit('close')">
      <header class="dialog__header">
        <h2 id="graph-title">关系图谱</h2>
        <button class="button" @click="dialog?.close()">关闭图谱</button>
      </header>
      <div class="toolbar">
        <div class="graph-tabs" role="group" aria-label="筛选节点类型">
          <button class="button" :aria-pressed="filter === ''" :disabled="busy" @click="setFilter('')">全部</button>
          <button v-for="(label, id) in itemKinds" :key="id" class="button" :disabled="busy" :aria-pressed="filter === id" @click="setFilter(id)">{{ label }}</button>
        </div>
        <label class="compact-filter">
          类型
          <select :value="filter" aria-label="筛选节点类型" :disabled="busy" @change="setFilter(($event.target as HTMLSelectElement).value)">
            <option value="">全部</option>
            <option v-for="(label, id) in itemKinds" :key="id" :value="id">{{ label }}</option>
          </select>
        </label>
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
              <button v-if="!hideTimeline && active.kind === 'entity'" class="button" @click="openTimeline">查看时间线</button>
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

    <TimelineWorkspace
      v-if="timelineOrigin"
      :initial-entity-id="timelineOrigin.id"
      :hide-graph="true"
      @close="timelineOrigin = null"
      @open-entry="openTimelineEntry"
    />
  </Teleport>
</template>

<style scoped>
.graph { width: min(68rem, calc(100vw - 2rem)); max-height: 94dvh; overflow: auto; }
.toolbar, .actions, .legend, .neighbor { display: flex; align-items: center; flex-wrap: wrap; gap: .45rem; }
.toolbar { padding: .6rem 1rem; border-bottom: 1px solid var(--line); }
.toolbar small { flex: 1; }
.layout { display: grid; grid-template-columns: minmax(0, 1fr) minmax(14rem, 28%); height: min(65dvh, 42rem); }
.board { display: grid; grid-template-columns: minmax(0, 1fr); grid-template-rows: minmax(0, 1fr) auto; background: var(--surface); min-width: 0; }
.graph-tabs { display: flex; flex-wrap: wrap; gap: 6px; }
.compact-filter { display: none; align-items: center; gap: .4rem; white-space: nowrap; }
.compact-filter select { min-width: 0; }
.canvas { background: radial-gradient(var(--line) .8px, transparent 1px) 0 0 / 16px 16px; position: relative; min-width: 0; overflow: hidden; min-height: 0; width: 100%; }
.legend { padding: .6rem; color: var(--muted); font-size: 12px; justify-content: center; gap: .9rem; }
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
@media(max-width: 720px) { .layout { grid-template-columns: minmax(0, 1fr); grid-template-rows: 42dvh auto; height: auto; } .toolbar { gap: .35rem; padding: .5rem .75rem; } .graph-tabs { display: none; } .compact-filter { display: flex; width: 100%; } .compact-filter select { flex: 1; min-width: 0; } }
</style>
