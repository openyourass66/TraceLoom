<script setup lang="ts">
import { computed, onMounted, ref, watch } from 'vue'
import type { EntrySummary } from './workspace'

const props = defineProps<{
  today: string
  entries: EntrySummary[]
  inline?: boolean
  activeDate?: string | null
}>()

const emit = defineEmits<{
  close: []
  openEntry: [EntrySummary]
  writeJournal: [string]
  selectDate: [string]
}>()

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
  if (!props.inline) {
    selected.value = month.value === props.today.slice(0, 7) ? props.today : `${month.value}-01`
  }
}

function goToToday(): void {
  month.value = props.today.slice(0, 7)
  selected.value = props.today
  if (props.inline) emit('selectDate', props.today)
}

function pickDate(date: string): void {
  selected.value = date
  if (props.inline) {
    emit('selectDate', date)
  }
}

const season = computed(() => '冬春夏秋'[Math.floor(Number(month.value.slice(5)) % 12 / 3)])

watch(() => props.activeDate, date => {
  if (!date) return
  selected.value = date
  month.value = date.slice(0, 7)
}, { immediate: true })

onMounted(() => { if (!props.inline) dialog.value?.showModal() })
</script>

<template>
  <Teleport to="body" :disabled="inline">
    <component
      :is="inline ? 'section' : 'dialog'"
      ref="dialog"
      :class="inline ? 'journal-inset' : 'confirmation-dialog journal-calendar'"
      aria-label="日记日历"
      @close="emit('close')"
    >
      <div v-if="inline" class="journal-landscape">{{ season }}日手记</div>
      <header v-else class="dialog__header">
        <h2 id="calendar-title">日记日历</h2>
        <button type="button" class="button" @click="dialog?.close()">关闭</button>
      </header>
      <div class="dialog__body">
        <div class="calendar-navigation">
          <button type="button" class="button" :disabled="month === '0001-01'" @click="moveMonth(-1)" aria-label="上月">{{ inline ? '‹' : '上月' }}</button>
          <h3 aria-live="polite">{{ month.slice(0, 4) }} 年 {{ Number(month.slice(5)) }} 月</h3>
          <button type="button" class="button" :disabled="month === '9999-12'" @click="moveMonth(1)" aria-label="下月">{{ inline ? '›' : '下月' }}</button>
          <button type="button" class="button calendar-today-btn" @click="goToToday">今天</button>
        </div>
        <div class="calendar-grid" role="group" aria-label="本月日期，从周一开始">
          <span v-for="weekday in weekdays" :key="weekday" class="calendar-weekday" aria-hidden="true">{{ weekday }}</span>
          <template v-for="(day, index) in calendarDays" :key="index">
            <button
              v-if="day"
              type="button"
              class="button calendar-day"
              :class="{ 'has-entries': day.count > 0 }"
              :aria-label="`${day.date}，${day.count} 篇日记`"
              :aria-pressed="selected === day.date"
              :aria-current="day.date === today ? 'date' : undefined"
              @click="pickDate(day.date)"
            >
              <span>{{ day.day }}</span>
              <span v-if="day.count" class="calendar-dot" aria-hidden="true"></span>
            </button>
            <span v-else aria-hidden="true"></span>
          </template>
        </div>
        <section v-if="!inline" class="calendar-journals" aria-label="已选日期">
          <div class="calendar-navigation">
            <h3>{{ selected }}</h3>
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
    </component>
  </Teleport>
</template>

<style scoped>
.journal-calendar { width: min(36rem, calc(100% - 2rem)); }
.journal-calendar .dialog__body { max-height: 72vh; overflow: auto; }
.calendar-navigation { display: flex; align-items: center; justify-content: space-between; flex-wrap: nowrap; gap: 4px; }
.calendar-navigation h3 { margin: 0; font-size: 1rem; white-space: nowrap; }
.calendar-grid { display: grid; grid-template-columns: repeat(7, minmax(0, 1fr)); gap: .25rem; margin-block: .75rem 1rem; }
.calendar-weekday { text-align: center; color: var(--muted); font-size: 11px; }
.calendar-day { display: grid; place-content: center; min-height: 2.5rem; padding: .1rem; position: relative; }
.calendar-day[aria-pressed="true"] { background: var(--sidebar); border-color: currentColor; }
.calendar-day[aria-current="date"] { font-weight: 700; }
.calendar-journals { border-top: 1px solid var(--line); padding-top: .75rem; }
.calendar-journals ul { padding: 0; margin: .5rem 0 0; list-style: none; }
.calendar-journals li + li { margin-top: .35rem; }
.calendar-journals li button { max-width: 100%; text-align: start; overflow-wrap: anywhere; }

/* Compact fixed inline calendar for Journal sidebar */
.journal-inset {
  flex: none;
  padding: 10px 12px 8px;
  border-bottom: 1px solid color-mix(in srgb, var(--line) 85%, transparent);
}
.journal-landscape {
  width: 100%;
  height: 112px;
  margin-bottom: 10px;
  padding: 10px 14px;
  display: flex;
  align-items: flex-end;
  justify-content: flex-end;
  color: #39291e;
  letter-spacing: 0.24em;
  font: 500 14px/1.2 var(--serif);
  background: url('./art/journal.webp') center / cover;
  border-radius: 11px;
}
.journal-inset .dialog__body { padding: 0; }
.journal-inset .calendar-navigation { gap: 2px; margin-bottom: 6px; }
.journal-inset .calendar-navigation h3 { font: 600 13px/1.3 var(--serif); flex: 1; text-align: center; }
.journal-inset .calendar-navigation button { min-height: 24px; min-width: 24px; font-size: 12px; padding: 2px 6px; border: 0; background: transparent; box-shadow: none; color: var(--muted); }
.journal-inset .calendar-navigation button:hover { background: var(--hover); color: var(--text); }
.journal-inset .calendar-today-btn { color: var(--accent) !important; font-weight: 500; }
.journal-inset .calendar-grid { margin: 0; gap: 1px; font-size: 12px; }
.journal-inset .calendar-day {
  box-shadow: none;
  background: transparent;
  border: 0;
  min-height: 26px;
  height: 26px;
  border-radius: 7px;
  font-size: 12px;
  color: var(--text);
}
.journal-inset .calendar-day:hover { background: var(--hover); }
.journal-inset .calendar-day[aria-current="date"] {
  color: var(--accent);
  font-weight: 700;
}
.journal-inset .calendar-day[aria-pressed="true"] {
  color: var(--on-accent);
  background: var(--accent);
}
.journal-inset .calendar-dot {
  position: absolute;
  bottom: 2px;
  left: 50%;
  width: 4px;
  height: 4px;
  border-radius: 50%;
  background: var(--accent);
  transform: translateX(-50%);
}
.journal-inset .calendar-day[aria-pressed="true"] .calendar-dot {
  background: var(--on-accent);
}
</style>
