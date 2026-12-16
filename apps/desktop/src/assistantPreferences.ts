export interface AssistantPreferences {
  redact: boolean
  includeHistory: boolean
  stream: boolean
  web: boolean
}

export const ASSISTANT_PREFERENCES_KEY = 'zhiji.assistant'

export const DEFAULT_ASSISTANT_PREFERENCES: Readonly<AssistantPreferences> = {
  redact: true,
  includeHistory: true,
  stream: false,
  web: false,
}

export function readAssistantPreferences(): AssistantPreferences {
  try {
    const raw = localStorage.getItem(ASSISTANT_PREFERENCES_KEY)
    if (!raw) return { ...DEFAULT_ASSISTANT_PREFERENCES }
    const saved: unknown = JSON.parse(raw)
    if (typeof saved !== 'object' || saved === null) return { ...DEFAULT_ASSISTANT_PREFERENCES }
    const record = saved as Record<string, unknown>
    return {
      redact: typeof record.redact === 'boolean' ? record.redact : DEFAULT_ASSISTANT_PREFERENCES.redact,
      includeHistory: typeof record.includeHistory === 'boolean'
        ? record.includeHistory
        : DEFAULT_ASSISTANT_PREFERENCES.includeHistory,
      stream: typeof record.stream === 'boolean' ? record.stream : DEFAULT_ASSISTANT_PREFERENCES.stream,
      web: typeof record.web === 'boolean' ? record.web : DEFAULT_ASSISTANT_PREFERENCES.web,
    }
  } catch {
    return { ...DEFAULT_ASSISTANT_PREFERENCES }
  }
}

export function saveAssistantPreferences(preferences: AssistantPreferences): boolean {
  try {
    localStorage.setItem(ASSISTANT_PREFERENCES_KEY, JSON.stringify({
      redact: preferences.redact,
      includeHistory: preferences.includeHistory,
      stream: preferences.stream,
      web: preferences.web,
    }))
    return true
  } catch {
    return false
  }
}
