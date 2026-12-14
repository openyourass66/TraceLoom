<script setup lang="ts">
import { computed, onBeforeUnmount, onMounted, ref, watch } from 'vue'
import {
  getAutomaticOrganization,
  materialContentUrl,
  pendingReviews,
  type EntrySummary,
  type PendingReview,
} from './workspace'
import NavIcon from './NavIcon.vue'

const props = defineProps<{
  entries: EntrySummary[]
  archived?: { journal: number; note: number }
  resumeEntry?: EntrySummary | null
  draftToday?: boolean
  ready: boolean
  loading: boolean
  error: string
  canImport: boolean
}>()

const emit = defineEmits<{
  openEntry: [EntrySummary]
  newJournal: []
  primaryJournal: []
  newNote: []
  review: []
  retry: []
  timeline: []
  import: []
  relations: []
  ask: []
  organize: []
  autoOrganize: []
}>()

const now = ref(new Date())
const pending = ref<PendingReview[]>([])
const pendingOrganization = ref<number | null>(null)
const reviewError = ref(false)
const loaded = ref(false)
let request = 0

const dateLabel = computed(() =>
  new Intl.DateTimeFormat('zh-CN', { dateStyle: 'full' }).format(now.value),
)
const greeting = computed(() => {
  const hour = now.value.getHours()
  if (hour < 5) return '夜深了'
  if (hour < 11) return '早安'
  if (hour < 14) return '中午好'
  if (hour < 18) return '下午好'
  return '晚上好'
})

const counts = computed(() => {
  const result = { journal: 0, note: 0, memory: 0 }
  for (const entry of props.entries) result[entry.kind]++
  return result
})
const archivedCount = computed(() => (props.archived?.journal ?? 0) + (props.archived?.note ?? 0))
const pendingCount = computed(() => pending.value.length + (pendingOrganization.value ?? 0))
const pendingHeadline = computed(() => {
  const first = pending.value[0]
  if (!first) return ''
  if (!first.source) return '有一条待确认记忆需要重新核对来源'
  return first.private ? '有一条私密待确认记忆' : first.title
})
const recentKnowledge = computed(() => props.entries.filter(entry => entry.kind === 'note').slice(0, 4))
const materialLabels = {
  image: '图片', pdf: 'PDF', audio: '音频', video: '视频',
  word: 'Word 文档', spreadsheet: 'Excel 表格', text: '文本文档', file: '文件',
} as const

function libraryLabel(entry: EntrySummary): string {
  if (entry.material) return materialLabels[entry.material.type]
  return '笔记'
}
const recentJournals = computed(() => props.entries.filter(entry => entry.kind === 'journal').slice(0, 4))

function shortDate(value: string): string {
  const date = new Date(value)
  if (Number.isNaN(date.getTime())) return value
  return date.toDateString() === now.value.toDateString()
    ? `今天 ${date.toLocaleTimeString('zh-CN', { hour: '2-digit', minute: '2-digit' })}`
    : date.toLocaleDateString('zh-CN', { month: 'long', day: 'numeric' })
}

function dayPart(value: string): string {
  const date = new Date(value)
  if (Number.isNaN(date.getTime())) return ''
  return date.toLocaleDateString('zh-CN', { month: 'short' })
}

function dayNumber(value: string): string {
  const date = new Date(value)
  if (Number.isNaN(date.getTime())) return '—'
  return String(date.getDate()).padStart(2, '0')
}

function kindLabel(entry: EntrySummary): string {
  if (entry.kind === 'journal') return '日记'
  if (entry.kind === 'memory') return '记忆'
  return '知识资料'
}

function displayTitle(entry: EntrySummary): string {
  if (entry.title?.trim()) return entry.title
  if (entry.kind !== 'journal') return '未命名资料'
  return `${shortDate(entry.event_date || entry.updated_at)} · 无题`
}

async function refreshReviews(): Promise<void> {
  const ticket = ++request
  loaded.value = false
  reviewError.value = false
  pending.value = []
  pendingOrganization.value = null
  if (!props.ready || props.loading) return

  const [reviewResult, organizationResult] = await Promise.allSettled([
    pendingReviews(),
    getAutomaticOrganization(0),
  ])
  if (ticket !== request) return

  if (reviewResult.status === 'fulfilled') pending.value = reviewResult.value ?? []
  if (organizationResult.status === 'fulfilled') {
    pendingOrganization.value = organizationResult.value.records.filter(record =>
      record.status === 'ready' || record.status === 'failed',
    ).length
  }
  reviewError.value = reviewResult.status === 'rejected' && organizationResult.status === 'rejected'
  loaded.value = true
}

watch(() => [props.ready, props.entries, props.loading], refreshReviews, { immediate: true })
defineExpose({ refreshReviews })

let timer: number | undefined
onMounted(() => {
  timer = window.setInterval(() => { now.value = new Date() }, 60_000)
})
onBeforeUnmount(() => {
  request++
  if (timer !== undefined) window.clearInterval(timer)
})
</script>

<template>
  <div class="document-scroll workspace-home">
    <div class="home-canvas">
      <section class="home-hero" aria-labelledby="home-title">
        <div class="home-hero__copy">
          <p class="home-hero__stamp">
            <span class="home-hero__date">{{ dateLabel }}</span>
            <span class="kicker">Today</span>
          </p>
          <h1 id="home-title">{{ greeting }}，把今天留在这里。</h1>
          <p>写下此刻，收好读过的资料。知迹会在需要的时候，把相关的日子和线索重新带到你面前。</p>
          <div class="home-actions">
            <button type="button" class="home-action home-action--primary" @click="emit('primaryJournal')">
              <NavIcon name="journal" />{{ draftToday ? '继续写日记' : '写日记' }}
            </button>
            <button type="button" class="home-action" @click="emit('newNote')">
              <NavIcon name="pen" />新建笔记
            </button>
            <button type="button" class="home-action" :disabled="!canImport" @click="emit('import')">
              <NavIcon name="import" />添加资料
            </button>
          </div>
        </div>
        <div class="home-metrics" aria-label="资料库真实统计">
          <div class="home-metric"><strong>{{ counts.journal }}</strong><span>生活日记</span></div>
          <div class="home-metric"><strong>{{ counts.note }}</strong><span>知识资料</span></div>
          <div class="home-metric"><strong>{{ counts.memory }}</strong><span>长期记忆</span></div>
          <div class="home-metric"><strong>{{ archivedCount }}</strong><span>已归档</span></div>
          <button type="button" class="home-metric home-metric--action" @click="emit('review')">
            <strong>{{ loaded ? pendingCount : '—' }}</strong><span>待确认</span>
          </button>
        </div>
      </section>

      <button
        v-if="resumeEntry"
        type="button"
        class="home-resume"
        @click="emit('openEntry', resumeEntry)"
      >
        <span class="home-resume__kicker kicker">Continue</span>
        <span class="home-resume__copy">
          <strong>{{ displayTitle(resumeEntry) }}</strong>
          <small>{{ kindLabel(resumeEntry) }} · {{ shortDate(resumeEntry.updated_at) }}</small>
        </span>
        <span class="home-resume__action">继续上次记录<NavIcon name="chevron-right" /></span>
      </button>

      <p v-if="error" class="home-notice" role="alert">
        {{ error }} <button type="button" @click="emit('retry')">重试</button>
      </p>
      <p v-else-if="loading || !ready" class="home-notice" role="status">
        {{ loading ? '正在读取资料库…' : '本地服务尚未就绪。' }}
      </p>

      <div v-else class="home-grid">
        <section class="home-panel home-recent-panel" aria-labelledby="home-recent-title">
          <header class="home-panel__heading">
            <div><p class="kicker">Recent</p><h2 id="home-recent-title">最近记录</h2></div>
            <button type="button" @click="emit('timeline')">查看时间线</button>
          </header>
          <ol v-if="entries.length" class="home-recent-list">
            <li v-for="entry in entries.slice(0, 6)" :key="entry.id">
              <button type="button" class="home-recent-row" @click="emit('openEntry', entry)">
                <span class="home-recent-row__date">
                  <strong>{{ dayNumber(entry.event_date || entry.updated_at) }}</strong>
                  <span>{{ dayPart(entry.event_date || entry.updated_at) }}</span>
                </span>
                <span class="home-recent-row__copy">
                  <strong>{{ entry.title || '未命名条目' }}</strong>
                  <small>{{ entry.tags.slice(0, 3).map(tag => `#${tag}`).join(' ') || '还没有标签' }}</small>
                </span>
                <span class="home-recent-row__kind">{{ kindLabel(entry) }} · {{ shortDate(entry.updated_at) }}</span>
              </button>
            </li>
          </ol>
          <div v-else class="home-empty">
            <NavIcon name="journal" />
            <p>还没有记录。写下第一篇日记，知迹会从这里开始。</p>
            <button type="button" class="home-action" @click="emit('newJournal')">写第一篇日记</button>
          </div>
        </section>

        <section class="home-review-card" aria-labelledby="home-weekly-title">
          <img src="./art/annual.webp" alt="" />
          <p class="kicker">This week</p>
          <h2 id="home-weekly-title">本周回望</h2>
          <slot />
        </section>

        <section class="home-panel home-library-panel" aria-labelledby="home-library-title">
          <header class="home-panel__heading">
            <div><p class="kicker">Library</p><h2 id="home-library-title">最近收进知识库</h2></div>
            <button type="button" @click="emit('organize')">整理资料</button>
          </header>
          <ul v-if="recentKnowledge.length" class="home-source-list">
            <li v-for="entry in recentKnowledge" :key="entry.id">
              <button type="button" @click="emit('openEntry', entry)">
                <span class="home-source-list__icon">
                  <img
                    v-if="entry.material?.type === 'image' && entry.material.state !== 'missing'"
                    :src="materialContentUrl(entry.id)"
                    alt=""
                    loading="lazy"
                  />
                  <NavIcon v-else name="note" />
                </span>
                <span class="home-source-list__copy">
                  <strong>{{ entry.title || '未命名资料' }}</strong>
                  <small>{{ libraryLabel(entry) }} · {{ entry.tags.slice(0, 3).map(tag => `#${tag}`).join(' ') || shortDate(entry.updated_at) }}</small>
                </span>
                <NavIcon name="chevron-right" />
              </button>
            </li>
          </ul>
          <div v-else class="home-empty home-empty--compact">
            <p>知识库还是空的。添加一份资料，或自己写一篇笔记。</p>
            <button type="button" class="home-action" :disabled="!canImport" @click="emit('import')">添加资料</button>
            <button type="button" class="home-action" @click="emit('newNote')">新建笔记</button>
          </div>
        </section>

        <section class="home-panel home-pending" aria-labelledby="home-pending-title">
          <div class="home-pending__head">
            <div><p class="kicker">Review</p><h2 id="home-pending-title">待你确认</h2></div>
            <span>{{ loaded ? pendingCount : '—' }} 条</span>
          </div>
          <p v-if="reviewError" role="alert">待确认内容读取失败。<button type="button" @click="refreshReviews">重试</button></p>
          <template v-else-if="pending.length">
            <strong>{{ pendingHeadline }}</strong>
            <p>待确认记忆会保留原文和来源，只有确认后才会成为正式记忆。</p>
            <button type="button" class="home-action" @click="emit('review')">查看并确认</button>
          </template>
          <template v-else-if="pendingOrganization">
            <strong>{{ pendingOrganization }} 条整理建议待查看</strong>
            <p>自动整理结果不会覆盖原文，可以逐条核对、编辑、撤销或锁定。</p>
            <button type="button" class="home-action" @click="emit('autoOrganize')">查看整理结果</button>
          </template>
          <template v-else>
            <strong>{{ loaded ? '现在没有待确认的内容' : '正在读取…' }}</strong>
            <p>新的待确认记忆和整理建议会连同原文、来源和隐私限制出现在这里。</p>
          </template>
        </section>

        <section class="home-panel home-quick-panel" aria-labelledby="home-quick-title">
          <header class="home-panel__heading">
            <div><p class="kicker">Continue</p><h2 id="home-quick-title">继续往前</h2></div>
          </header>
          <div class="home-actions home-actions--grid">
            <button type="button" class="home-action" @click="emit('timeline')"><NavIcon name="timeline" />时间线</button>
            <button type="button" class="home-action" @click="emit('relations')"><NavIcon name="graph" />关系</button>
            <button type="button" class="home-action" @click="emit('ask')"><NavIcon name="assistant" />问问知迹</button>
          </div>
          <p v-if="recentJournals.length" class="home-quick-note">
            最近写于 {{ shortDate(recentJournals[0].updated_at) }}：{{ recentJournals[0].title || '未命名日记' }}
          </p>
        </section>
      </div>
    </div>
  </div>
</template>
