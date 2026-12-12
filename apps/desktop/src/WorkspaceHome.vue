<script setup lang="ts">
import { computed } from 'vue'
import ReviewReports from './ReviewReports.vue'
import type { EntrySummary } from './workspace'

const props = defineProps<{ entries: EntrySummary[]; ready: boolean; loading: boolean; error: string }>()
const emit = defineEmits<{ openEntry: [EntrySummary]; newJournal: []; newNote: []; review: []; retry: [] }>()

const counts = computed(() => {
  const total = { journal: 0, note: 0, memory: 0 }
  for (const entry of props.entries) total[entry.kind] += 1
  return total
})
const recent = computed(() => props.entries.slice(0, 8))
const kindLabels = { journal: '日记', note: '资料', memory: '记忆' }
const dateFormatter = new Intl.DateTimeFormat('zh-CN', { dateStyle: 'medium' })
</script>

<template>
  <div class="document-scroll">
    <section class="document-sheet workspace-home" aria-labelledby="home-heading">
      <h2 id="home-heading">首页</h2>
      <div class="home-actions">
        <button type="button" class="button button--primary" @click="emit('newJournal')">记录今天</button>
        <button type="button" class="button" @click="emit('newNote')">新建笔记</button>
        <button type="button" class="button" :disabled="!ready" @click="emit('review')">待审核记忆</button>
      </div>
      <p v-if="error" role="alert">
        {{ error }} <button type="button" class="button" :disabled="!ready || loading" @click="emit('retry')">重试</button>
      </p>
      <p v-else-if="loading" role="status">正在读取资料库…</p>
      <template v-else-if="ready || entries.length">
        <dl class="home-counts" aria-label="资料库统计">
          <div><dt>日记</dt><dd>{{ counts.journal }}</dd></div>
          <div><dt>知识资料</dt><dd>{{ counts.note }}</dd></div>
          <div><dt>个人记忆</dt><dd>{{ counts.memory }}</dd></div>
        </dl>
        <ReviewReports :entries="entries" :ready="ready" @open-entry="emit('openEntry', $event)" />
        <h3>最近记录</h3>
        <p v-if="!recent.length">资料库暂无记录。</p>
        <ul v-else class="home-recent">
          <li v-for="entry in recent" :key="entry.id">
            <button type="button" class="entry-open" :disabled="!ready" @click="emit('openEntry', entry)">
              <span class="entry-text">
                <span class="entry-title">{{ entry.title }}</span>
                <span class="entry-detail">
                  {{ kindLabels[entry.kind] }} · {{ entry.event_date || dateFormatter.format(new Date(entry.updated_at)) }}
                  <span v-if="entry.private"> · 私密</span>
                </span>
              </span>
            </button>
          </li>
        </ul>
      </template>
      <p v-else>本地服务尚未就绪。</p>
    </section>
  </div>
</template>

<style scoped>
.workspace-home h2 { margin-block: 0 1rem; font-size: 1.5rem; }
.workspace-home h3 { margin-block: 1.5rem .65rem; font-size: 1rem; }
.home-actions { display: flex; flex-wrap: wrap; gap: .5rem; }
.home-counts { display: grid; grid-template-columns: repeat(3, minmax(0, 1fr)); gap: .5rem; margin: 1.25rem 0 0; }
.home-counts div { border: 1px solid var(--line); border-radius: 5px; padding: .55rem; }
.home-counts dt { font-size: .8rem; color: var(--muted); }
.home-counts dd { margin: .25rem 0 0; font-size: 1.25rem; }
.home-recent { margin: 0; padding: 0; list-style: none; border-top: 1px solid var(--line); }
.home-recent li { border-bottom: 1px solid var(--line); }
</style>
