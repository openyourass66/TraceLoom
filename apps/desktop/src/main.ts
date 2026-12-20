import { createApp } from 'vue'
import App from './App.vue'
import './style.css'
import './atelier.css'
import './shell-v2.css'
import './cursors.css'

function initAppearance(): void {
  const apply = (systemDark: boolean): void => {
    let palette = 'dai'
    let mode = 'system'
    try {
      const raw = localStorage.getItem('zhiji.appearance')
      if (raw) {
        const saved = JSON.parse(raw) as Record<string, unknown>
        if (saved.palette === 'dai' || saved.palette === 'red' || saved.palette === 'apricot' || saved.palette === 'violet') {
          palette = saved.palette
        } else if (saved.palette === 'blue') {
          palette = 'dai'
        } else if (saved.palette === 'gray') {
          palette = 'violet'
        }
        if (saved.mode === 'system' || saved.mode === 'light' || saved.mode === 'dark') {
          mode = saved.mode
        }
      }
    } catch {
      // 存储不可读时沿用默认外观。
    }
    const root = document.documentElement
    root.dataset.palette = palette
    root.dataset.mode = mode === 'system' ? (systemDark ? 'dark' : 'light') : mode
  }

  const media = typeof window.matchMedia === 'function'
    ? window.matchMedia('(prefers-color-scheme: dark)')
    : null
  apply(media?.matches ?? false)
  media?.addEventListener('change', (event) => apply(event.matches))

  const motion = typeof window.matchMedia === 'function'
    ? window.matchMedia('(prefers-reduced-motion: reduce)')
    : null
  document.documentElement.dataset.motion = motion?.matches ? 'reduce' : 'full'
  motion?.addEventListener('change', (event) => {
    document.documentElement.dataset.motion = event.matches ? 'reduce' : 'full'
  })
}

initAppearance()
createApp(App).mount('#app')
