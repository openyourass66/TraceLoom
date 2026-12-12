<script setup lang="ts">
import { computed, onMounted, ref } from 'vue'
import type { EntrySummary } from './workspace'

const props = defineProps<{ today: string; entries: EntrySummary[] }>()
const emit = defineEmits<{ close: []; openEntry: [EntrySummary]; writeJournal: [string] }>()

const dialog = ref<HTMLDialogElement | null>(null)
const month = ref(props.today.slice(0, 7))
const selected = ref(props.today)
const weekdays = ['一', '二', '三', '四', '五', '六', '日']

const byDate = computed(() => {
  const groups = new Map<string, EntrySummary[]>()
  for (const entry of props.entries) {
    if (entry.kind !== 'journal' || !entry.event_date || entry.deleted_at) continue
    const group = groups.get(entry.event_date)
    if (group) group.push(entry)
    else groups.set(entry.event_date, [entry])
  }
  return groups
})
const selectedEntries = computed(() => byDate.value.get(selected.value) ?? [])

function firstDay(value: string): Date {
  const [year, monthNumber] = value.split('-').map(Number)
  const result = new Date(0)
  result.setUTCFullYear(year, monthNumber - 1, 1)
  return result
}

const calendarDays = computed(() => {
  const first = firstDay(month.value)
  const leading = (first.getUTCDay() + 6) % 7
  const next = firstDay(month.value)
  next.setUTCMonth(next.getUTCMonth() + 1, 0)
  const days = Array.from({ length: next.getUTCDate() }, (_, index) => {
    const day = index + 1
    const date = `${month.value}-${String(day).padStart(2, '0')}`
    return { day, date, count: byDate.value.get(date)?.length ?? 0 }
  })
  return [...Array<null>(leading).fill(null), ...days]
})

function moveMonth(offset: number): void {
  const next = firstDay(month.value)
  next.setUTCMonth(next.getUTCMonth() + offset)
  month.value = next.toISOString().slice(0, 7)
  selected.value = month.value === props.today.slice(0, 7) ? props.today : `${month.value}-01`
}

function goToToday(): void {
  month.value = props.today.slice(0, 7)
  selected.value = props.today
}

onMounted(() => dialog.value?.showModal())
</script>

<template>
  <Teleport to="body">
    <dialog ref="dialog" class="confirmation-dialog journal-calendar" aria-labelledby="calendar-title" @close="emit('close')">
      <header class="dialog__header">
        <h2 id="calendar-title">日记日历</h2>
        <button type="button" class="button" @click="dialog?.close()">关闭</button>
      </header>
      <div class="dialog__body">
        <div class="calendar-navigation">
          <button type="button" class="button" :disabled="month === '0001-01'" @click="moveMonth(-1)">上月</button>
          <h3 aria-live="polite">{{ month }}</h3>
          <button type="button" class="button" :disabled="month === '9999-12'" @click="moveMonth(1)">下月</button>
          <button type="button" class="button" @click="goToToday">今天</button>
        </div>
        <div class="calendar-grid" role="group" aria-label="本月日期，从周一开始">
          <span v-for="weekday in weekdays" :key="weekday" class="calendar-weekday" aria-hidden="true">{{ weekday }}</span>
          <template v-for="(day, index) in calendarDays" :key="index">
            <button
              v-if="day"
              type="button"
              class="button calendar-day"
              :aria-label="`${day.date}，${day.count} 篇日记`"
              :aria-pressed="selected === day.date"
              :aria-current="day.date === today ? 'date' : undefined"
              @click="selected = day.date"
            >
              {{ day.day }}
              <small v-if="day.count" aria-hidden="true">{{ day.count }} 篇</small>
            </button>
            <span v-else aria-hidden="true"></span>
          </template>
        </div>
        <section class="calendar-journals" aria-labelledby="calendar-selected-date">
          <div class="calendar-navigation">
            <h3 id="calendar-selected-date">{{ selected }}</h3>
            <button type="button" class="button button--primary" @click="emit('writeJournal', selected)">写这天的日记</button>
          </div>
          <p v-if="!selectedEntries.length">这天没有日记。</p>
          <ul v-else>
            <li v-for="entry in selectedEntries" :key="entry.id">
              <button type="button" class="button" @click="emit('openEntry', entry)">{{ entry.title }}</button>
            </li>
          </ul>
        </section>
      </div>
    </dialog>
  </Teleport>
</template>

<style scoped>
.journal-calendar { width: min(36rem, calc(100% - 2rem)); }
.journal-calendar .dialog__body { max-height: 72vh; overflow: auto; }
.calendar-navigation { display: flex; align-items: center; justify-content: space-between; flex-wrap: wrap; gap: .4rem; }
.calendar-navigation h3 { margin: 0; font-size: 1rem; }
.calendar-grid { display: grid; grid-template-columns: repeat(7, minmax(0, 1fr)); gap: .25rem; margin-block: .75rem 1rem; }
.calendar-weekday { text-align: center; color: var(--muted); }
.calendar-day { display: grid; place-content: center; min-height: 2.5rem; padding: .1rem; }
.calendar-day small { font-size: .68rem; }
.calendar-day[aria-pressed="true"] { background: var(--sidebar); border-color: currentColor; }
.calendar-day[aria-current="date"] { font-weight: 700; }
.calendar-journals { border-top: 1px solid var(--line); padding-top: .75rem; }
.calendar-journals ul { padding: 0; margin: .5rem 0 0; list-style: none; }
.calendar-journals li + li { margin-top: .35rem; }
.calendar-journals li button { max-width: 100%; text-align: start; overflow-wrap: anywhere; }
</style>
