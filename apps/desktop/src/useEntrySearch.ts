import { computed, onScopeDispose, ref, watch, type Ref } from 'vue'
import { searchEntries, type EntryKind, type MemoryType, type EntrySearchQuery, type EntrySearchResult, type OrganizationView } from './workspace'

const TYPE_DELAY_MS = 75
const SEMANTIC_DELAY_MS = 350
const INDEXING_POLL_MS = 80

export function useEntrySearch(
  active: () => boolean,
  ready: () => boolean,
  kind: Ref<EntryKind | 'all'>,
  organization: Ref<OrganizationView>,
  category: Ref<string>,
  memoryType: Ref<MemoryType | ''>,
) {
  const text = ref('')
  const tag = ref('')
  const dateFrom = ref('')
  const dateTo = ref('')
  const related = ref(false)
  const semantic = ref(false)
  const entries = ref<EntrySearchResult[]>([])
  const nextOffset = ref<number | null>(null)
  const indexing = ref<{ done: number; total: number } | null>(null)
  const busy = ref(false)
  const error = ref<'' | 'query' | 'date-range' | 'semantic'>('')

  const hasFilters = computed(() =>
    Boolean(tag.value.trim() || dateFrom.value || dateTo.value || related.value || semantic.value))
  const showing = computed(() => active() && Boolean(text.value || tag.value.trim() || dateFrom.value || dateTo.value))
  const query = computed<Omit<EntrySearchQuery, 'offset'> | null>(() => {
    if (!showing.value || !ready()) {
      return null
    }
    return {
      q: text.value,
      memory_type: kind.value === 'memory' ? memoryType.value || null : null,
      kind: kind.value === 'all' ? null : kind.value,
      date_from: dateFrom.value || null,
      date_to: dateTo.value || null,
      tag: tag.value.trim() || null,
      organization: organization.value,
      category: category.value || null,
      related: related.value,
      semantic: semantic.value && Boolean(text.value.trim()),
    }
  })

  let revision = 0
  let timer: ReturnType<typeof setTimeout> | undefined
  let pollTimer: ReturnType<typeof setTimeout> | undefined

  function invalidate(): number {
    if (timer !== undefined) {
      clearTimeout(timer)
      timer = undefined
    }
    if (pollTimer !== undefined) {
      clearTimeout(pollTimer)
      pollTimer = undefined
    }
    indexing.value = null
    return ++revision
  }

  async function load(pageQuery: Omit<EntrySearchQuery, 'offset'>, offset: number, request: number): Promise<boolean> {
    busy.value = true
    error.value = ''
    try {
      const page = await searchEntries({ ...pageQuery, offset })
      if (request === revision) {
        entries.value = offset === 0 ? page.results : [...entries.value, ...page.results]
        nextOffset.value = page.next_offset
        if (page.indexing && offset === 0) {
          indexing.value = { done: page.indexing.done, total: page.indexing.total }
          pollTimer = setTimeout(() => {
            pollTimer = undefined
            void load(pageQuery, 0, request)
          }, INDEXING_POLL_MS)
          return true
        }
        indexing.value = null
        return true
      }
    } catch {
      if (request === revision) {
        indexing.value = null
        error.value = pageQuery.semantic ? 'semantic' : 'query'
      }
    } finally {
      if (request === revision && pollTimer === undefined) {
        busy.value = false
      }
    }
    return false
  }

  function firstPage(delay = 0): void {
    const request = invalidate()
    const current = query.value
    entries.value = []
    nextOffset.value = null
    busy.value = false
    error.value = ''
    if (!current) {
      return
    }
    if (current.date_from && current.date_to && current.date_from > current.date_to) {
      error.value = 'date-range'
      return
    }
    if (delay === 0) {
      void load(current, 0, request)
    } else {
      busy.value = true
      timer = setTimeout(() => {
        timer = undefined
        void load(current, 0, request)
      }, delay)
    }
  }

  async function loadMore(): Promise<boolean> {
    const current = query.value
    const offset = nextOffset.value
    if (current && offset !== null && !busy.value) {
      return load(current, offset, invalidate())
    }
    return false
  }

  function resetFilters(): void {
    tag.value = ''
    dateFrom.value = ''
    dateTo.value = ''
    related.value = false
    semantic.value = false
  }

  // Semantic comparison and related-entry recall are alternative search modes.
  watch(semantic, (enabled) => {
    if (enabled) {
      related.value = false
    }
  })
  watch(related, (enabled) => {
    if (enabled) {
      semantic.value = false
    }
  })
  watch(query, () => firstPage(semantic.value && text.value.trim() ? SEMANTIC_DELAY_MS : TYPE_DELAY_MS), { flush: 'sync' })
  onScopeDispose(invalidate)

  return {
    text, tag, dateFrom, dateTo, related, semantic, hasFilters, showing, entries, nextOffset, indexing, busy, error,
    firstPage, loadMore, resetFilters,
  }
}
