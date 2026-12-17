<script setup lang="ts">
import { computed, nextTick, onBeforeUnmount, onMounted, ref, watch } from 'vue'
import AssistantSettings from './AssistantSettings.vue'
import BackupSchedule from './BackupSchedule.vue'
import ModelSettings from './ModelSettings.vue'
import NavIcon from './NavIcon.vue'
import {
  checkAppUpdate,
  describeUpdateError,
  getAutoCheckUpdate,
  openUpdateUrl,
  setAutoCheckUpdate,
  type UpdateCheckResult,
} from './update'
import { workspaceIsEncrypted, type EntrySummary } from './workspace'

type Palette = 'dai' | 'red' | 'apricot' | 'violet'
type Mode = 'system' | 'light' | 'dark'
type SettingsSectionId = 'general' | 'ai' | 'data'

interface PanelDef {
  id: string
  title: string
  description: string
  icon: string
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

const autoCheckUpdate = ref(getAutoCheckUpdate())
const updateChecking = ref(false)
const updateResult = ref<UpdateCheckResult | null>(null)
const updateError = ref('')

const backupDialog = ref<HTMLDialogElement | null>(null)
const backupEncrypt = ref(true)
const backupVerify = ref(false)

const restoreDialog = ref<HTMLDialogElement | null>(null)
const restoreEncrypted = ref(false)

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

watch(autoCheckUpdate, (enabled) => {
  setAutoCheckUpdate(enabled)
})

watch(() => props.page, () => {
  selectedIndex.value = 0
})

async function runUpdateCheck(): Promise<void> {
  if (updateChecking.value) return
  updateChecking.value = true
  updateError.value = ''
  try {
    updateResult.value = await checkAppUpdate()
  } catch (cause) {
    updateError.value = describeUpdateError(cause)
  } finally {
    updateChecking.value = false
  }
}

async function downloadUpdate(url: string): Promise<void> {
  try {
    await openUpdateUrl(url)
  } catch (cause) {
    updateError.value = describeUpdateError(cause)
  }
}

const panels: Record<'settings' | 'import', ReadonlyArray<PanelDef>> = {
  settings: [
    {
      id: 'general',
      title: '通用',
      description: '主题外观、当前资料库与版本更新。',
      icon: 'sliders',
      actions: ['open-library'],
    },
    {
      id: 'ai',
      title: 'AI 与模型',
      description: '配置模型服务、默认模型与问答偏好。',
      icon: 'sparkles',
      actions: [],
    },
    {
      id: 'data',
      title: '数据与备份',
      description: '管理自动备份、手动备份、恢复与资料导出。',
      icon: 'shield',
      actions: [],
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
  'open-library': { title: '切换资料库', desc: '打开或切换到本机其他知迹资料库目录。' },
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
const backupCmd = computed(() => commandMap.value.get('backup'))
const encryptedBackupCmd = computed(() => commandMap.value.get('encrypted-backup'))
const offsiteCmd = computed(() => commandMap.value.get('offsite'))
const restoreCmd = computed(() => commandMap.value.get('restore-backup'))
const restoreEncryptedCmd = computed(() => commandMap.value.get('restore-encrypted-backup'))
const exportCmd = computed(() => commandMap.value.get('export'))

const canBackup = computed(() =>
  Boolean(backupCmd.value && !backupCmd.value.disabled)
  || Boolean(encryptedBackupCmd.value && !encryptedBackupCmd.value.disabled)
  || Boolean(offsiteCmd.value && !offsiteCmd.value.disabled),
)
const canRestore = computed(() =>
  Boolean(restoreCmd.value && !restoreCmd.value.disabled)
  || Boolean(restoreEncryptedCmd.value && !restoreEncryptedCmd.value.disabled),
)

function openBackupDialog(): void {
  backupEncrypt.value = Boolean(encryptedBackupCmd.value)
  backupVerify.value = false
  backupDialog.value?.showModal()
}

function submitBackup(): void {
  let action = 'backup'
  if (backupEncrypt.value) {
    action = backupVerify.value && offsiteCmd.value ? 'offsite' : 'encrypted-backup'
  }
  backupDialog.value?.close()
  emit('run', action)
}

function openRestoreDialog(): void {
  restoreEncrypted.value = false
  restoreDialog.value?.showModal()
}

function submitRestore(): void {
  const action = restoreEncrypted.value ? 'restore-encrypted-backup' : 'restore-backup'
  restoreDialog.value?.close()
  emit('run', action)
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
          <button
            v-for="(item, index) in currentPanels"
            :key="item.id"
            type="button"
            class="settings-nav__item"
            :aria-pressed="index === selectedIndex"
            @click="selectedIndex = index"
          >
            <NavIcon :name="item.icon" />
            <span>{{ item.title }}</span>
          </button>
        </nav>
      </aside>

      <div class="settings-content">
        <div class="settings-content__inner">
          <header class="settings-header">
            <h2>{{ section.title }}</h2>
            <p>{{ section.description }}</p>
          </header>

          <!-- 设置：通用 -->
          <template v-if="page === 'settings' && sectionId === 'general'">
            <section class="settings-card" aria-labelledby="settings-theme-title">
              <div class="settings-card__head">
                <h3 id="settings-theme-title">外观</h3>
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
                  <small>关闭页面过渡与微动画，降低视觉干扰。</small>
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
                  <small v-if="encrypted !== null">{{ encrypted ? '已启用加密保护' : '标准本地资料库' }}</small>
                </div>
                <button
                  v-for="item in sectionActions"
                  :key="item.id"
                  type="button"
                  class="button"
                  :disabled="item.disabled"
                  @click="emit('run', item.id)"
                >
                  切换资料库
                </button>
              </div>
            </section>

            <section class="settings-card" aria-labelledby="settings-update-title">
              <div class="settings-card__head">
                <h3 id="settings-update-title">版本更新</h3>
              </div>
              <div class="settings-row">
                <div class="settings-row__info">
                  <strong v-if="updateResult?.has_update" class="settings-update-new">
                    发现新版本 v{{ updateResult.latest_version }}（当前 v{{ updateResult.current_version }}）
                  </strong>
                  <strong v-else-if="updateResult">
                    已是最新版本（v{{ updateResult.current_version }}）
                  </strong>
                  <strong v-else>检查应用更新</strong>
                  <small>从 GitHub Releases 检查最新版本，不上传任何个人资料。</small>
                </div>
                <div class="settings-row__actions">
                  <button type="button" class="button" :disabled="updateChecking" @click="runUpdateCheck">
                    {{ updateChecking ? '检查中…' : '检查更新' }}
                  </button>
                  <button
                    v-if="updateResult?.has_update"
                    type="button"
                    class="button button--primary"
                    @click="downloadUpdate(updateResult.download_url || updateResult.release_url)"
                  >
                    前往下载
                  </button>
                </div>
              </div>
              <label class="settings-row settings-row--toggle">
                <span class="settings-row__info">
                  <strong>启动时自动检查更新</strong>
                  <small>应用打开后在后台静默检查是否有新版本。</small>
                </span>
                <span class="switch">
                  <input v-model="autoCheckUpdate" type="checkbox" />
                  <span class="switch__track" aria-hidden="true"></span>
                </span>
              </label>
              <p v-if="updateError" class="settings-warn" role="alert">{{ updateError }}</p>
              <pre v-if="updateResult?.has_update && updateResult.notes" class="settings-update-notes">{{ updateResult.notes }}</pre>
            </section>
          </template>

          <!-- 设置：AI 与模型 -->
          <template v-else-if="page === 'settings' && sectionId === 'ai'">
            <ModelSettings :embedded="true" />
            <AssistantSettings />
          </template>

          <!-- 设置：数据与备份 -->
          <template v-else-if="page === 'settings' && sectionId === 'data'">
            <section class="settings-card" aria-labelledby="settings-auto-backup-title">
              <div class="settings-card__head">
                <h3 id="settings-auto-backup-title">自动备份</h3>
              </div>
              <BackupSchedule :embedded="true" />
            </section>

            <section class="settings-card" aria-labelledby="settings-manual-data-title">
              <div class="settings-card__head">
                <h3 id="settings-manual-data-title">备份与迁移</h3>
              </div>
              <div class="settings-row">
                <div class="settings-row__info">
                  <strong>备份资料库</strong>
                  <small>打包当前资料库，支持标准 ZIP 或密码加密的 .zjb 备份。</small>
                </div>
                <button type="button" class="button button--primary" :disabled="!canBackup" @click="openBackupDialog">
                  备份资料库
                </button>
              </div>
              <div class="settings-row">
                <div class="settings-row__info">
                  <strong>恢复备份</strong>
                  <small>从历史 .zip 或 .zjb 加密备份文件恢复到新目录，不影响当前资料库。</small>
                </div>
                <button type="button" class="button" :disabled="!canRestore" @click="openRestoreDialog">
                  恢复备份
                </button>
              </div>
              <div v-if="exportCmd" class="settings-row">
                <div class="settings-row__info">
                  <strong>导出明文资料</strong>
                  <small>将日记与笔记以可读格式导出到指定文件夹。</small>
                </div>
                <button type="button" class="button" :disabled="exportCmd.disabled" @click="emit('run', exportCmd.id)">
                  导出资料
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

    <!-- 统一备份弹窗 -->
    <Teleport to="body">
      <dialog ref="backupDialog" class="confirmation-dialog settings-dialog" aria-labelledby="backup-dialog-title">
        <header class="dialog__header">
          <h2 id="backup-dialog-title">备份资料库</h2>
          <button type="button" class="button" @click="backupDialog?.close()">取消</button>
        </header>
        <div class="dialog__body settings-dialog__body">
          <label class="settings-choice">
            <input v-model="backupEncrypt" type="radio" :value="true" />
            <span>
              <strong>加密备份（.zjb）</strong>
              <small>使用自定义密码加密保护，适合存入网盘、U 盘或异地保存。</small>
            </span>
          </label>
          <label class="settings-choice">
            <input v-model="backupEncrypt" type="radio" :value="false" />
            <span>
              <strong>标准备份（.zip）</strong>
              <small>未加密压缩包，便于本机快速归档与直接解压查看。</small>
            </span>
          </label>
          <label v-if="backupEncrypt && offsiteCmd" class="settings-subcheck">
            <input v-model="backupVerify" type="checkbox" />
            <span>写入后回读校验（推荐用于移动硬盘、NAS 或云盘同步目录）</span>
          </label>
          <div class="settings-dialog__actions">
            <button type="button" class="button button--primary" @click="submitBackup">
              {{ backupEncrypt ? '下一步：设置密码' : '选择保存位置' }}
            </button>
            <button type="button" class="button" @click="backupDialog?.close()">取消</button>
          </div>
        </div>
      </dialog>
    </Teleport>

    <!-- 统一恢复弹窗 -->
    <Teleport to="body">
      <dialog ref="restoreDialog" class="confirmation-dialog settings-dialog" aria-labelledby="restore-dialog-title">
        <header class="dialog__header">
          <h2 id="restore-dialog-title">恢复备份</h2>
          <button type="button" class="button" @click="restoreDialog?.close()">取消</button>
        </header>
        <div class="dialog__body settings-dialog__body">
          <label class="settings-choice">
            <input v-model="restoreEncrypted" type="radio" :value="false" />
            <span>
              <strong>从标准备份恢复（.zip）</strong>
              <small>选择历史明文 ZIP 备份文件并恢复到新文件夹。</small>
            </span>
          </label>
          <label class="settings-choice">
            <input v-model="restoreEncrypted" type="radio" :value="true" />
            <span>
              <strong>从加密备份恢复（.zjb）</strong>
              <small>输入备份密码解密并恢复加密备份文件。</small>
            </span>
          </label>
          <div class="settings-dialog__actions">
            <button type="button" class="button button--primary" @click="submitRestore">
              {{ restoreEncrypted ? '下一步：输入密码' : '选择备份文件' }}
            </button>
            <button type="button" class="button" @click="restoreDialog?.close()">取消</button>
          </div>
        </div>
      </dialog>
    </Teleport>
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
  grid-template-columns: 224px minmax(0, 1fr);
}

.settings-sidebar {
  display: flex;
  flex-direction: column;
  gap: 16px;
  padding: 22px 14px 20px 18px;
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
  gap: 4px;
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
  padding: 28px clamp(20px, 4vw, 48px) 48px;
}

.settings-content__inner {
  width: 100%;
  max-width: 760px;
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
  margin: 4px 0 0;
  font-size: 13px;
  color: var(--muted);
  line-height: 1.55;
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
  line-height: 1.5;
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

.settings-row__actions {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 8px;
  flex: none;
}

.settings-path {
  font-family: "Cascadia Mono", Consolas, monospace;
  font-size: 11px !important;
  overflow-wrap: anywhere;
}

.settings-update-new {
  color: var(--accent) !important;
}

.settings-update-notes {
  margin: 0;
  padding: 10px 12px;
  border: 1px solid var(--line);
  border-radius: 8px;
  background: var(--surface);
  color: var(--text);
  font: 12px/1.6 var(--sans, inherit);
  white-space: pre-wrap;
  max-height: 160px;
  overflow: auto;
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

.settings-dialog {
  width: min(460px, calc(100% - 32px));
}

.settings-dialog__body {
  display: grid;
  gap: 10px;
}

.settings-choice {
  display: flex;
  align-items: flex-start;
  gap: 10px;
  padding: 12px 14px;
  border: 1px solid var(--line);
  border-radius: 10px;
  background: var(--surface);
  cursor: pointer;
}

.settings-choice input {
  margin-top: 3px;
}

.settings-choice span {
  display: grid;
  gap: 3px;
}

.settings-choice strong {
  font-size: 13px;
  color: var(--text);
}

.settings-choice small {
  font-size: 12px;
  color: var(--muted);
  line-height: 1.5;
}

.settings-subcheck {
  display: flex;
  align-items: flex-start;
  gap: 8px;
  padding: 4px 2px 0;
  font-size: 12px;
  color: var(--muted);
  cursor: pointer;
}

.settings-subcheck input {
  margin-top: 2px;
}

.settings-dialog__actions {
  display: flex;
  flex-wrap: wrap;
  gap: 8px;
  padding-top: 6px;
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
