<script setup lang="ts">
import { computed, ref } from 'vue'
import AssistantSettings from './AssistantSettings.vue'
import NavIcon from './NavIcon.vue'
import SettingsOverview from './SettingsOverview.vue'
const props = defineProps<{
  page: 'settings' | 'import'
  commands: ReadonlyArray<{ id: string; label: string; disabled?: boolean }>
}>()
const emit = defineEmits<{ run: [id: string] }>()
const panels = {
  settings: [
    { title: '模型与预算', icon: 'settings', actions: ['model-settings'] },
    { title: '问答与对话', icon: 'assistant', actions: [] as string[] },
    { title: '隐私与审计', icon: 'graph', actions: ['cloud-audit', 'encrypt-library'] },
    { title: '备份与迁移', icon: 'auto', actions: ['backup', 'encrypted-backup', 'offsite', 'backup-schedule', 'restore-backup', 'restore-encrypted-backup', 'export', 'open-library'] },
    { title: '开放接口', icon: 'timeline', actions: ['access'] },
    { title: '检索维护', icon: 'search', actions: ['rebuild-search'] },
  ],
  import: [
    { title: '本机资料', icon: 'note', actions: ['import', 'import-folder', 'folder-watch'] },
    { title: '网页与剪贴板', icon: 'import', actions: ['import-web', 'import-clipboard'] },
    { title: '聊天记录', icon: 'assistant', actions: ['chat_import'] },
  ],
}
const details: Record<string, string> = {
  'model-settings': '配置模型服务、任务分配、备用模型，查看用量并设置预算。',
  'cloud-audit': '核对云端请求的工作流、服务商和发送记录。',
  'encrypt-library': '为当前资料库创建受密码保护的加密副本。',
  'backup': '完整备份包含明文资料，请妥善保管备份文件。',
  'encrypted-backup': '使用密码保护本次完整备份。',
  offsite: '将加密备份保存到其他位置。',
  'backup-schedule': '设置自动备份计划和保留策略。',
  'restore-backup': '从完整备份恢复资料库。',
  'restore-encrypted-backup': '使用备份密码解密并恢复资料。',
  export: '以明文导出资料，注意文件保存位置。',
  'open-library': '切换到另一个本机资料库。',
  access: '管理外部应用访问授权、令牌和撤销。',
  'rebuild-search': '在本机重新建立索引，保留原始条目。',
  import: '选择本机文件，将内容导入知识库。',
  'import-folder': '批量导入文件夹中的资料。',
  'folder-watch': '管理已授权的本机监控目录。',
  'import-web': '输入网址，提取网页正文和来源。',
  'import-clipboard': '在保存前预览并编辑剪贴板文字。',
  chat_import: '导入已导出的聊天记录。',
}
const selected = ref(0)
const section = computed(() => panels[props.page][selected.value])
const actions = computed(() => props.commands.filter(item => section.value.actions.includes(item.id)))
</script>

<template>
  <main class="management">
    <h1>{{ page === 'settings' ? '设置' : '导入资料' }}</h1>
    <div class="management-grid">
      <nav aria-label="管理分类">
        <button v-for="(item, index) in panels[page]" :key="item.title" :aria-pressed="index === selected" @click="selected = index">
          <NavIcon :name="item.icon" />{{ item.title }}
        </button>
      </nav>
      <section>
        <h2>{{ section.title }}</h2>
        <SettingsOverview v-if="page === 'settings' && section.title !== '问答与对话'" />
        <AssistantSettings
          v-if="page === 'settings' && section.title === '问答与对话'"
          @models="emit('run', 'model-settings')"
        />
        <article v-for="item in actions" :key="item.id">
          <h3>{{ item.label.replace('…','') }}</h3>
          <p>{{ details[item.id] }}</p>
          <button class="button" :disabled="item.disabled" @click="emit('run', item.id)">{{ item.label }}</button>
        </article>
      </section>
    </div>
  </main>
</template>

<style scoped>
.management { overflow: auto; padding: 20px clamp(16px, 3vw, 44px); }
h1, h2 { font: bold 22px var(--serif); margin: 0 0 20px; }
h2 { font-size: 18px; }
.management-grid { display: grid; grid-template-columns: minmax(176px, 32%) 1fr; }
nav { border-right: 1px solid var(--line); padding-right: 16px; }
nav button { display: flex; align-items: center; gap: 12px; border: 0; border-bottom: 1px solid var(--line); background: transparent; border-radius: 10px; padding: 11px 12px; width: 100%; }
nav button:hover { background: var(--hover); }
nav button[aria-pressed=true] { background: var(--active); color: var(--accent); }
section { padding: 3px 0 20px 32px; }
article { padding-bottom: 20px; border-bottom: 1px solid var(--line); margin-bottom: 20px; }
h3 { font-size: 14px; margin: 0; }
p { color: var(--muted); margin: 6px 0 14px; }
@media (max-width: 760px) {
  .management-grid { display: block; }
  nav { display: flex; flex-wrap: wrap; border: 0; padding: 0; }
  nav button { width: auto; }
  section { padding: 22px 0; }
}
</style>
