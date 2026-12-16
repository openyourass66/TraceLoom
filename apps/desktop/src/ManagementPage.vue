<script setup lang="ts">
import { computed, nextTick, onBeforeUnmount, onMounted, ref, watch } from 'vue'
import AssistantSettings from './AssistantSettings.vue'
import BackupSchedule from './BackupSchedule.vue'
import CloudAudit from './CloudAudit.vue'
import DesktopExtensions from './DesktopExtensions.vue'
import ModelSettings from './ModelSettings.vue'
import NavIcon from './NavIcon.vue'
import SettingsOverview from './SettingsOverview.vue'
import { workspaceIsEncrypted, type EntrySummary } from './workspace'

type Palette = 'dai' | 'red' | 'apricot' | 'violet'
type Mode = 'system' | 'light' | 'dark'
type SettingsSectionId = 'general' | 'models' | 'assistant' | 'privacy' | 'backup' | 'access' | 'search'

interface PanelDef {
  id: string
  title: string
  description: string
  icon: string
  group?: string
  actions: string[]
}

const props = withDefaults(defineProps<{
  page: 'settings' | 'import'
  commands: ReadonlyArray<{ id: string; label: string; disabled?: boolean }>
  entries?: ReadonlyArray<EntrySummary>
  libraryPath?: string | null
  isReady?: boolean
}>(), {
  entries: () => [],
  libraryPath: null,
  isReady: true,
})

const emit = defineEmits<{ run: [id: string] }>()

const STORAGE_KEY = 'zhiji.appearance'
const palettes: ReadonlyArray<{ value: Palette; label: string; desc: string; primary: string; tint: string }> = [
  { value: 'dai', label: '青黛', desc: '沉静青绿', primary: '#315d61', tint: '#e4eeef' },
  { value: 'red', label: '朱砂', desc: '温润暖红', primary: '#8f4b42', tint: '#f3e5e2' },
  { value: 'apricot', label: '暖杏', desc: '纸页琥珀', primary: '#8a5b2f', tint: '#f3eadb' },
  { value: 'violet', label: '雾紫', desc: '柔和烟紫', primary: '#5d5378', tint: '#ebe8f2' },
]
const modes: ReadonlyArray<{ value: Mode; label: string }> = [
  { value: 'system', label: '跟随系统' },
  { value: 'light', label: '浅色' },
  { value: 'dark', label: '深色' },
]

const palette = ref<Palette>('dai')
const mode = ref<Mode>('system')
const reduceMotion = ref(false)
const systemDark = ref(false)
const storageFailed = ref(false)
const encrypted = ref<boolean | null>(null)
let media: MediaQueryList | null = null
let syncingExternal = false

function normalizePalette(value: unknown): Palette | null {
  if (value === 'dai' || value === 'red' || value === 'apricot' || value === 'violet') return value
  if (value === 'blue') return 'dai'
  if (value === 'gray') return 'violet'
  return null
}

function readAppearance(): void {
  try {
    const raw = localStorage.getItem(STORAGE_KEY)
    if (!raw) return
    const saved = JSON.parse(raw) as Record<string, unknown>
    const nextPalette = normalizePalette(saved.palette)
    if (nextPalette) palette.value = nextPalette
    if (saved.mode === 'system' || saved.mode === 'light' || saved.mode === 'dark') mode.value = saved.mode
    if (saved.motion === 'reduce') reduceMotion.value = true
    else if (saved.motion === 'full') reduceMotion.value = false
  } catch {
    // 存储不可读时沿用默认外观。
  }
}

function applyAppearance(): void {
  const root = document.documentElement
  root.dataset.palette = palette.value
  root.dataset.mode = mode.value === 'system' ? (systemDark.value ? 'dark' : 'light') : mode.value
  root.dataset.motion = reduceMotion.value ? 'reduce' : 'full'
}

function saveAppearance(): void {
  try {
    storageFailed.value = false
    localStorage.setItem(STORAGE_KEY, JSON.stringify({
      palette: palette.value,
      mode: mode.value,
      motion: reduceMotion.value ? 'reduce' : 'full',
    }))
  } catch {
    storageFailed.value = true
  }
}

function handleSystemThemeChange(event: MediaQueryListEvent): void {
  systemDark.value = event.matches
  applyAppearance()
}

function onAppearanceChanged(): void {
  syncingExternal = true
  readAppearance()
  applyAppearance()
  void nextTick(() => {
    syncingExternal = false
  })
}

watch([palette, mode, reduceMotion], () => {
  applyAppearance()
  if (syncingExternal) return
  saveAppearance()
  window.dispatchEvent(new Event('zhiji:appearance-changed'))
})

const panels: Record<'settings' | 'import', ReadonlyArray<PanelDef>> = {
  settings: [
    {
      id: 'general',
      group: '偏好',
      title: '外观与通用',
      description: '自定义主题配色、明暗模式、动效偏好，并查看当前资料库与运行概览。',
      icon: 'sliders',
      actions: ['open-library'],
    },
    {
      id: 'models',
      group: '智能与 AI',
      title: '模型与预算',
      description: '管理模型服务配置、按任务分配默认与备用模型，控制每月和每日预算限额（元）。',
      icon: 'settings',
      actions: [],
    },
    {
      id: 'assistant',
      group: '智能与 AI',
      title: '问答与对话',
      description: '配置「问问知迹」的默认脱敏、对话历史附带、流式输出与联网检索选项。',
      icon: 'assistant',
      actions: [],
    },
    {
      id: 'privacy',
      group: '安全与数据',
      title: '隐私与审计',
      description: '管理资料库加密副本，核对每一条发往云端模型的实际请求记录。',
      icon: 'graph',
      actions: ['encrypt-library'],
    },
    {
      id: 'backup',
      group: '安全与数据',
      title: '备份与迁移',
      description: '配置自动备份计划，执行手动备份、加密备份、恢复和资料导出。',
      icon: 'auto',
      actions: ['backup', 'encrypted-backup', 'offsite', 'restore-backup', 'restore-encrypted-backup', 'export', 'open-library'],
    },
    {
      id: 'access',
      group: '安全与数据',
      title: '开放接口',
      description: '按条目授予本机只读访问权限，生成临时 REST / MCP 令牌或随时撤销。',
      icon: 'timeline',
      actions: [],
    },
    {
      id: 'search',
      group: '安全与数据',
      title: '检索与维护',
      description: '在本机重建全文检索索引，不影响任何原始日记与资料。',
      icon: 'search',
      actions: ['rebuild-search'],
    },
  ],
  import: [
    {
      id: 'local',
      title: '本机资料',
      description: '从本机文件、文件夹或持续监控目录导入资料到知识库。',
      icon: 'note',
      actions: ['import', 'import-folder', 'folder-watch'],
    },
    {
      id: 'web',
      title: '网页与剪贴板',
      description: '抓取网页正文并保留来源，或直接将剪贴板内容整理保存。',
      icon: 'import',
      actions: ['import-web', 'import-clipboard'],
    },
    {
      id: 'chat',
      title: '聊天记录',
      description: '导入已导出的 ChatGPT、QQ 或微信聊天记录并保留原件。',
      icon: 'assistant',
      actions: ['chat_import'],
    },
  ],
}

const details: Record<string, { title: string; desc: string }> = {
  'encrypt-library': { title: '创建加密资料库副本', desc: '为当前资料库创建受密码保护的独立加密副本，原库保持不变。' },
  backup: { title: '创建完整备份', desc: '打包当前资料库为明文 ZIP 备份文件，请妥善保管。' },
  'encrypted-backup': { title: '创建加密备份', desc: '使用自定义口令加密保护本次完整备份。' },
  offsite: { title: '异地加密备份', desc: '将加密备份写入移动硬盘、NAS 或云盘同步目录并回读校验。' },
  'restore-backup': { title: '从完整备份恢复', desc: '选择历史明文备份包并恢复资料库内容。' },
  'restore-encrypted-backup': { title: '从加密备份恢复', desc: '输入备份口令解密并恢复加密备份包。' },
  export: { title: '导出明文资料', desc: '将资料以可读格式导出到指定目录，注意保存位置安全。' },
  'open-library': { title: '切换资料库', desc: '打开或切换到本机其他知迹资料库目录。' },
  'rebuild-search': { title: '重建本机检索索引', desc: '重新扫描并生成全文检索索引，不会修改原始条目。' },
  import: { title: '导入本机文件', desc: '选择一个或多个文档文件导入知识库。' },
  'import-folder': { title: '导入文件夹', desc: '批量扫描并导入指定文件夹中的资料。' },
  'folder-watch': { title: '关联监控目录', desc: '管理自动同步新文件的本机资料目录。' },
  'import-web': { title: '导入网址', desc: '输入网页链接，提取正文与来源信息。' },
  'import-clipboard': { title: '导入剪贴板', desc: '预览并编辑当前剪贴板文字后保存。' },
  chat_import: { title: '导入聊天记录', desc: '支持 ChatGPT JSON、QQ TXT 与微信 CSV 导出文件。' },
}

const selectedIndex = ref(0)
const currentPanels = computed(() => panels[props.page])
const section = computed(() => currentPanels.value[selectedIndex.value] ?? currentPanels.value[0])
const sectionId = computed(() => section.value.id as SettingsSectionId)

const commandMap = computed(() => {
  const map = new Map<string, { id: string; label: string; disabled?: boolean }>()
  for (const item of props.commands) map.set(item.id, item)
  return map
})

function actionsFor(ids: string[]) {
  return ids
    .map(id => commandMap.value.get(id))
    .filter((item): item is { id: string; label: string; disabled?: boolean } => Boolean(item))
}

const sectionActions = computed(() => actionsFor(section.value.actions))
const backupCreateActions = computed(() => actionsFor(['backup', 'encrypted-backup', 'offsite']))
const backupRestoreActions = computed(() => actionsFor(['restore-backup', 'restore-encrypted-backup', 'export']))

function selectSectionById(id: SettingsSectionId): void {
  const idx = currentPanels.value.findIndex(item => item.id === id)
  if (idx >= 0) selectedIndex.value = idx
}

function showGroupHeader(index: number): boolean {
  const current = currentPanels.value[index]
  if (!current?.group) return false
  if (index === 0) return true
  return currentPanels.value[index - 1]?.group !== current.group
}

const libraryName = computed(() => {
  if (!props.libraryPath) return '未打开资料库'
  const parts = props.libraryPath.split(/[\\/]/).filter(Boolean)
  return parts[parts.length - 1] || props.libraryPath
})

onMounted(() => {
  syncingExternal = true
  readAppearance()
  if (typeof window.matchMedia === 'function') {
    media = window.matchMedia('(prefers-color-scheme: dark)')
    systemDark.value = media.matches
    media.addEventListener('change', handleSystemThemeChange)
  }
  applyAppearance()
  void nextTick(() => {
    syncingExternal = false
  })
  window.addEventListener('zhiji:appearance-changed', onAppearanceChanged)
  if (props.page === 'settings') {
    void workspaceIsEncrypted()
      .then(result => { encrypted.value = result === true })
      .catch(() => { encrypted.value = null })
  }
})

onBeforeUnmount(() => {
  window.removeEventListener('zhiji:appearance-changed', onAppearanceChanged)
  media?.removeEventListener('change', handleSystemThemeChange)
})
</script>

<template>
  <main class="settings-shell">
    <div class="settings-layout">
      <aside class="settings-sidebar" aria-label="管理分类">
        <header class="settings-sidebar__head">
          <h1>{{ page === 'settings' ? '设置' : '导入资料' }}</h1>
          <p v-if="page === 'settings'" class="settings-sidebar__sub" :title="libraryPath || undefined">
            {{ libraryName }}
          </p>
        </header>
        <nav class="settings-nav">
          <template v-for="(item, index) in currentPanels" :key="item.id">
            <div v-if="showGroupHeader(index)" class="settings-nav__group">{{ item.group }}</div>
            <button
              type="button"
              class="settings-nav__item"
              :aria-pressed="index === selectedIndex"
              @click="selectedIndex = index"
            >
              <NavIcon :name="item.icon" />
              <span>{{ item.title }}</span>
            </button>
          </template>
        </nav>
      </aside>

      <div class="settings-content">
        <div class="settings-content__inner">
          <header class="settings-header">
            <h2>{{ section.title }}</h2>
            <p>{{ section.description }}</p>
          </header>

          <!-- 设置：外观与通用 -->
          <template v-if="page === 'settings' && sectionId === 'general'">
            <section class="settings-card" aria-labelledby="settings-theme-title">
              <div class="settings-card__head">
                <h3 id="settings-theme-title">主题配色</h3>
                <p>选择适合长时间阅读与书写的界面色调，立即生效并自动保存。</p>
              </div>
              <div class="palette-grid" role="radiogroup" aria-label="主题配色">
                <button
                  v-for="item in palettes"
                  :key="item.value"
                  type="button"
                  role="radio"
                  class="palette-card"
                  :aria-checked="palette === item.value"
                  @click="palette = item.value"
                >
                  <span class="palette-card__swatch" :style="{ background: item.tint }">
                    <i :style="{ background: item.primary }"></i>
                  </span>
                  <span class="palette-card__meta">
                    <strong>{{ item.label }}</strong>
                    <small>{{ item.desc }}</small>
                  </span>
                </button>
              </div>

              <div class="settings-row">
                <div class="settings-row__info">
                  <strong>明暗模式</strong>
                  <small>跟随系统自动切换，或固定为浅色 / 深色模式。</small>
                </div>
                <div class="segmented" role="radiogroup" aria-label="明暗模式">
                  <button
                    v-for="item in modes"
                    :key="item.value"
                    type="button"
                    role="radio"
                    class="segmented__btn"
                    :aria-checked="mode === item.value"
                    @click="mode = item.value"
                  >
                    {{ item.label }}
                  </button>
                </div>
              </div>

              <label class="settings-row settings-row--toggle">
                <span class="settings-row__info">
                  <strong>减少界面动效</strong>
                  <small>关闭页面过渡与微动画，降低视觉干扰和资源占用。</small>
                </span>
                <span class="switch">
                  <input v-model="reduceMotion" type="checkbox" />
                  <span class="switch__track" aria-hidden="true"></span>
                </span>
              </label>
              <p v-if="storageFailed" class="settings-warn" role="alert">本机存储不可用，外观设置仅在本次运行中生效。</p>
            </section>

            <section class="settings-card" aria-labelledby="settings-library-title">
              <div class="settings-card__head">
                <h3 id="settings-library-title">当前资料库</h3>
              </div>
              <div class="settings-row">
                <div class="settings-row__info">
                  <strong>{{ libraryName }}</strong>
                  <small class="settings-path">{{ libraryPath || '尚未加载本机资料库路径' }}</small>
                  <small v-if="encrypted !== null">加密状态：{{ encrypted ? '已启用加密保护' : '标准本地资料库' }}</small>
                </div>
                <button
                  v-for="item in sectionActions"
                  :key="item.id"
                  type="button"
                  class="button"
                  :disabled="item.disabled"
                  @click="emit('run', item.id)"
                >
                  {{ item.label.replace('…', '') }}
                </button>
              </div>
            </section>

            <section class="settings-card settings-card--overview">
              <SettingsOverview />
            </section>
          </template>

          <!-- 设置：模型与预算 -->
          <template v-else-if="page === 'settings' && sectionId === 'models'">
            <ModelSettings :embedded="true" />
          </template>

          <!-- 设置：问答与对话 -->
          <template v-else-if="page === 'settings' && sectionId === 'assistant'">
            <AssistantSettings @models="selectSectionById('models')" />
          </template>

          <!-- 设置：隐私与审计 -->
          <template v-else-if="page === 'settings' && sectionId === 'privacy'">
            <section class="settings-card" aria-labelledby="settings-encrypt-title">
              <div class="settings-card__head">
                <h3 id="settings-encrypt-title">资料库保护</h3>
              </div>
              <div v-for="item in sectionActions" :key="item.id" class="settings-row">
                <div class="settings-row__info">
                  <strong>{{ details[item.id]?.title || item.label.replace('…', '') }}</strong>
                  <small>{{ details[item.id]?.desc }}</small>
                </div>
                <button type="button" class="button" :disabled="item.disabled" @click="emit('run', item.id)">
                  {{ item.label }}
                </button>
              </div>
            </section>

            <section class="settings-card" aria-labelledby="settings-audit-title">
              <div class="settings-card__head">
                <h3 id="settings-audit-title">云端发送审计</h3>
                <p>查看发往外部模型服务商的每一次请求与完整报文。</p>
              </div>
              <CloudAudit :embedded="true" />
            </section>
          </template>

          <!-- 设置：备份与迁移 -->
          <template v-else-if="page === 'settings' && sectionId === 'backup'">
            <section class="settings-card" aria-labelledby="settings-auto-backup-title">
              <div class="settings-card__head">
                <h3 id="settings-auto-backup-title">自动备份计划</h3>
              </div>
              <BackupSchedule :embedded="true" />
            </section>

            <section v-if="backupCreateActions.length" class="settings-card" aria-labelledby="settings-manual-backup-title">
              <div class="settings-card__head">
                <h3 id="settings-manual-backup-title">手动备份</h3>
              </div>
              <div v-for="item in backupCreateActions" :key="item.id" class="settings-row">
                <div class="settings-row__info">
                  <strong>{{ details[item.id]?.title || item.label.replace('…', '') }}</strong>
                  <small>{{ details[item.id]?.desc }}</small>
                </div>
                <button type="button" class="button" :disabled="item.disabled" @click="emit('run', item.id)">
                  {{ item.label }}
                </button>
              </div>
            </section>

            <section v-if="backupRestoreActions.length" class="settings-card" aria-labelledby="settings-restore-title">
              <div class="settings-card__head">
                <h3 id="settings-restore-title">恢复与导出</h3>
              </div>
              <div v-for="item in backupRestoreActions" :key="item.id" class="settings-row">
                <div class="settings-row__info">
                  <strong>{{ details[item.id]?.title || item.label.replace('…', '') }}</strong>
                  <small>{{ details[item.id]?.desc }}</small>
                </div>
                <button type="button" class="button" :disabled="item.disabled" @click="emit('run', item.id)">
                  {{ item.label }}
                </button>
              </div>
            </section>
          </template>

          <!-- 设置：开放接口 -->
          <template v-else-if="page === 'settings' && sectionId === 'access'">
            <section class="settings-card" aria-labelledby="settings-access-title">
              <div class="settings-card__head">
                <h3 id="settings-access-title">本机只读访问授权</h3>
              </div>
              <DesktopExtensions
                v-if="isReady"
                page="access"
                :entries="[...entries]"
                :embedded="true"
              />
              <p v-else class="settings-empty">请先打开本机资料库后再管理开放接口授权。</p>
            </section>
          </template>

          <!-- 设置：检索与维护 -->
          <template v-else-if="page === 'settings' && sectionId === 'search'">
            <section class="settings-card">
              <div v-for="item in sectionActions" :key="item.id" class="settings-row">
                <div class="settings-row__info">
                  <strong>{{ details[item.id]?.title || item.label.replace('…', '') }}</strong>
                  <small>{{ details[item.id]?.desc }}</small>
                </div>
                <button type="button" class="button button--primary" :disabled="item.disabled" @click="emit('run', item.id)">
                  {{ item.label }}
                </button>
              </div>
            </section>
          </template>

          <!-- 导入资料 -->
          <template v-else>
            <section class="settings-card">
              <div v-for="item in sectionActions" :key="item.id" class="settings-row">
                <div class="settings-row__info">
                  <strong>{{ details[item.id]?.title || item.label.replace('…', '') }}</strong>
                  <small>{{ details[item.id]?.desc }}</small>
                </div>
                <button type="button" class="button" :disabled="item.disabled" @click="emit('run', item.id)">
                  {{ item.label }}
                </button>
              </div>
            </section>
          </template>
        </div>
      </div>
    </div>
  </main>
</template>

<style scoped>
.settings-shell {
  height: 100%;
  min-height: 0;
  overflow: hidden;
  display: flex;
  flex-direction: column;
}

.settings-layout {
  flex: 1;
  min-height: 0;
  display: grid;
  grid-template-columns: 236px minmax(0, 1fr);
}

.settings-sidebar {
  display: flex;
  flex-direction: column;
  gap: 14px;
  padding: 22px 14px 20px 20px;
  border-right: 1px solid var(--line);
  background: color-mix(in srgb, var(--sidebar, var(--surface)) 55%, transparent);
  overflow-y: auto;
}

.settings-sidebar__head h1 {
  margin: 0;
  padding-inline: 10px;
  font: 600 20px/1.3 var(--serif);
  color: var(--text);
}

.settings-sidebar__sub {
  margin: 4px 0 0;
  padding-inline: 10px;
  font-size: 11px;
  color: var(--muted);
  white-space: nowrap;
  overflow: hidden;
  text-overflow: ellipsis;
}

.settings-nav {
  display: grid;
  gap: 3px;
}

.settings-nav__group {
  margin: 12px 0 4px;
  padding-inline: 10px;
  font-size: 11px;
  font-weight: 600;
  letter-spacing: 0.06em;
  color: var(--faint, var(--muted));
}

.settings-nav__group:first-child {
  margin-top: 2px;
}

.settings-nav__item {
  display: flex;
  align-items: center;
  gap: 10px;
  width: 100%;
  padding: 9px 12px;
  border: 0;
  border-radius: 9px;
  background: transparent;
  color: var(--text);
  font-size: 13px;
  text-align: left;
  cursor: pointer;
  transition: background 0.14s ease, color 0.14s ease;
}

.settings-nav__item:hover {
  background: var(--hover);
}

.settings-nav__item[aria-pressed="true"] {
  background: var(--active);
  color: var(--accent);
  font-weight: 600;
}

.settings-nav__item :deep(svg) {
  width: 16px;
  height: 16px;
  flex: none;
  opacity: 0.85;
}

.settings-content {
  min-height: 0;
  overflow-y: auto;
  padding: 26px clamp(20px, 4vw, 48px) 48px;
}

.settings-content__inner {
  width: 100%;
  max-width: 780px;
  margin-inline: auto;
  display: grid;
  gap: 16px;
}

.settings-header {
  padding-bottom: 4px;
}

.settings-header h2 {
  margin: 0;
  font: 600 20px/1.35 var(--serif);
  color: var(--text);
}

.settings-header p {
  margin: 5px 0 0;
  font-size: 13px;
  color: var(--muted);
  line-height: 1.6;
}

.settings-card {
  display: grid;
  gap: 14px;
  padding: 18px 20px;
  border: 1px solid var(--line);
  border-radius: 14px;
  background: var(--paper, var(--surface));
}

.settings-card__head h3 {
  margin: 0;
  font-size: 14px;
  font-weight: 650;
  color: var(--text);
}

.settings-card__head p {
  margin: 4px 0 0;
  font-size: 12px;
  color: var(--muted);
  line-height: 1.55;
}

.settings-card--overview :deep(.settings-overview) {
  margin-bottom: 0;
  padding-bottom: 0;
  border-bottom: 0;
}

.settings-row {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 16px;
  padding-top: 12px;
  border-top: 1px solid color-mix(in srgb, var(--line) 75%, transparent);
}

.settings-card > .settings-row:first-child,
.settings-card__head + .settings-row {
  padding-top: 2px;
  border-top: 0;
}

.settings-row--toggle {
  cursor: pointer;
}

.settings-row__info {
  display: grid;
  gap: 3px;
  min-width: 0;
}

.settings-row__info strong {
  font-size: 13px;
  font-weight: 600;
  color: var(--text);
}

.settings-row__info small {
  font-size: 12px;
  color: var(--muted);
  line-height: 1.5;
}

.settings-path {
  font-family: "Cascadia Mono", Consolas, monospace;
  font-size: 11px !important;
  overflow-wrap: anywhere;
}

.palette-grid {
  display: grid;
  grid-template-columns: repeat(auto-fit, minmax(145px, 1fr));
  gap: 10px;
}

.palette-card {
  display: flex;
  align-items: center;
  gap: 10px;
  padding: 10px 12px;
  border: 1.5px solid var(--line);
  border-radius: 11px;
  background: var(--surface);
  color: var(--text);
  text-align: left;
  cursor: pointer;
  transition: border-color 0.14s ease, background 0.14s ease;
}

.palette-card:hover {
  border-color: color-mix(in srgb, var(--accent) 45%, var(--line));
}

.palette-card[aria-checked="true"] {
  border-color: var(--accent);
  background: color-mix(in srgb, var(--accent) 7%, var(--surface));
}

.palette-card__swatch {
  display: grid;
  place-items: center;
  width: 30px;
  height: 30px;
  border-radius: 50%;
  flex: none;
  border: 1px solid rgb(0 0 0 / 8%);
}

.palette-card__swatch i {
  display: block;
  width: 14px;
  height: 14px;
  border-radius: 50%;
}

.palette-card__meta {
  display: grid;
  gap: 1px;
}

.palette-card__meta strong {
  font-size: 13px;
  font-weight: 600;
}

.palette-card__meta small {
  font-size: 11px;
  color: var(--muted);
}

.segmented {
  display: inline-flex;
  padding: 3px;
  border: 1px solid var(--line);
  border-radius: 9px;
  background: var(--bg, var(--surface));
  gap: 2px;
  flex: none;
}

.segmented__btn {
  padding: 5px 12px;
  border: 0;
  border-radius: 6px;
  background: transparent;
  color: var(--muted);
  font-size: 12px;
  cursor: pointer;
}

.segmented__btn[aria-checked="true"] {
  background: var(--paper, var(--surface));
  color: var(--text);
  font-weight: 600;
  box-shadow: 0 1px 2px rgb(0 0 0 / 8%);
}

.switch {
  position: relative;
  display: inline-flex;
  align-items: center;
  flex: none;
}

.switch input {
  position: absolute;
  opacity: 0;
  width: 40px;
  height: 22px;
  margin: 0;
  cursor: pointer;
}

.switch__track {
  position: relative;
  width: 40px;
  height: 22px;
  border-radius: 99px;
  background: color-mix(in srgb, var(--line) 90%, var(--muted));
  transition: background 0.16s ease;
}

.switch__track::after {
  content: '';
  position: absolute;
  top: 2px;
  left: 2px;
  width: 18px;
  height: 18px;
  border-radius: 50%;
  background: #fff;
  box-shadow: 0 1px 3px rgb(0 0 0 / 22%);
  transition: transform 0.16s ease;
}

.switch input:checked + .switch__track {
  background: var(--accent);
}

.switch input:checked + .switch__track::after {
  transform: translateX(18px);
}

.switch input:focus-visible + .switch__track {
  outline: 2px solid var(--accent);
  outline-offset: 2px;
}

.settings-warn {
  margin: 0;
  color: var(--danger, #c43e3e);
  font-size: 12px;
}

.settings-empty {
  margin: 0;
  color: var(--muted);
  font-size: 13px;
}

@media (max-width: 780px) {
  .settings-layout {
    grid-template-columns: 1fr;
    grid-template-rows: auto minmax(0, 1fr);
  }

  .settings-sidebar {
    border-right: 0;
    border-bottom: 1px solid var(--line);
    padding: 14px 16px;
    gap: 10px;
  }

  .settings-nav {
    display: flex;
    flex-wrap: wrap;
    gap: 6px;
  }

  .settings-nav__group {
    display: none;
  }

  .settings-nav__item {
    width: auto;
    padding: 7px 10px;
  }

  .settings-row {
    flex-direction: column;
    align-items: flex-start;
  }
}
</style>
