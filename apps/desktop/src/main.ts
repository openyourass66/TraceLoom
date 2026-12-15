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
    let motion = 'full'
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
        if (saved.motion === 'reduce') motion = 'reduce'
      }
    } catch {
      // 存储不可读时沿用默认外观。
    }
    const root = document.documentElement
    root.dataset.palette = palette
    root.dataset.mode = mode === 'system' ? (systemDark ? 'dark' : 'light') : mode
    root.dataset.motion = motion
  }

  const media = typeof window.matchMedia === 'function'
    ? window.matchMedia('(prefers-color-scheme: dark)')
    : null
  apply(media?.matches ?? false)
  media?.addEventListener('change', (event) => apply(event.matches))
}

initAppearance()
createApp(App).mount('#app')
