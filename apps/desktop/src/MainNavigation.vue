<script setup lang="ts">
import NavIcon from './NavIcon.vue'

interface NavItem {
  id: string
  label: string
}

interface NavGroup {
  title?: string
  items: NavItem[]
  dividerBefore?: boolean
}

defineProps<{
  active: string
  collapsed: boolean
  disabled: string[]
}>()

const emit = defineEmits<{
  choose: [id: string]
}>()

const groups: ReadonlyArray<NavGroup> = [
  {
    items: [
      { id: 'home', label: '首页' },
      { id: 'journal', label: '日记' },
      { id: 'note', label: '知识库' },
    ],
  },
  {
    title: '记忆',
    items: [
      { id: 'memory', label: '个人记忆' },
      { id: 'graph', label: '关系图谱' },
      { id: 'timeline', label: '时间线' },
    ],
  },
  {
    title: '智能',
    items: [
      { id: 'assistant', label: 'AI 助手' },
      { id: 'reports', label: 'AI 回顾' },
    ],
  },
  {
    title: '管理',
    items: [
      { id: 'import', label: '导入资料' },
      { id: 'auto', label: '自动整理' },
    ],
  },
  {
    dividerBefore: true,
    items: [
      { id: 'trash', label: '回收站' },
      { id: 'settings', label: '设置' },
    ],
  },
]
</script>

<template>
  <nav
    class="main-navigation"
    :class="{ 'main-navigation--collapsed': collapsed }"
    aria-label="主导航"
  >
    <div class="main-navigation__brand">
      <span class="main-navigation__mark" aria-hidden="true"><NavIcon name="mountain" /></span>
      <span class="main-navigation__wordmark">知迹</span>
    </div>

    <div class="main-navigation__sections">
      <template v-for="group in groups" :key="group.title ?? group.items[0]?.id">
        <div
          v-if="group.dividerBefore"
          class="main-navigation__divider"
          role="separator"
          aria-hidden="true"
        ></div>
        <p v-if="group.title" class="main-navigation__group-title">
          {{ group.title }}
        </p>
        <div class="main-navigation__group">
          <button
            v-for="item in group.items"
            :key="item.id"
            type="button"
            class="main-navigation__item"
            :title="item.label"
            :aria-label="item.label"
            :aria-current="active === item.id ? 'page' : undefined"
            :disabled="disabled.includes(item.id)"
            @click="emit('choose', item.id)"
          >
            <span class="main-navigation__icon" aria-hidden="true">
              <NavIcon :name="item.id" />
            </span>
            <span class="main-navigation__label">{{ item.label }}</span>
          </button>
        </div>
      </template>
    </div>
  </nav>
</template>

<style scoped>
.main-navigation {
  min-height: 0;
  overflow-y: auto;
  scrollbar-width: thin;
  border-right: 1px solid var(--line);
  background: linear-gradient(155deg, var(--chrome), var(--sidebar));
}
.main-navigation__brand {
  display: flex;
  align-items: center;
  height: 60px;
  gap: 12px;
  padding-inline: 22px;
}
.main-navigation__mark {
  display: grid;
  place-items: center;
  width: 28px;
  height: 30px;
  border-radius: 6px;
  background: linear-gradient(140deg, #c9964e, #935c29);
  color: #fffdf5;
  transform: rotate(-4deg);
  box-shadow: 0 3px 8px rgb(125 80 35 / 18%);
}
.main-navigation__wordmark { font: 600 24px/1 var(--serif); letter-spacing: .13em; }
.main-navigation__sections { padding: 0 12px 12px; }
.main-navigation__group { display: grid; gap: 3px; }
.main-navigation__group-title { margin: 12px 12px 5px; color: var(--muted); font-size: 12px; letter-spacing: .08em; }
.main-navigation__divider { height: 1px; background: var(--line); margin: 11px 3px 8px; }
.main-navigation__item {
  display: flex;
  align-items: center;
  gap: 12px;
  height: 36px;
  padding-inline: 12px;
  border: 0;
  border-radius: 10px;
  background: transparent;
  white-space: nowrap;
  text-align: left;
}
.main-navigation__item:hover:not(:disabled) { background: var(--hover); }
.main-navigation__item[aria-current="page"] {
  color: var(--on-accent);
  background: var(--accent);
  font-weight: 600;
  box-shadow: 0 3px 9px rgb(28 53 89 / 13%);
}
.main-navigation__item[aria-current="page"]:hover:not(:disabled) { background: var(--accent-hover); }
.main-navigation__icon { display: inline-flex; }
.main-navigation--collapsed :is(.main-navigation__wordmark, .main-navigation__group-title, .main-navigation__label) { display: none; }
.main-navigation--collapsed :is(.main-navigation__brand, .main-navigation__item) { justify-content: center; padding-inline: 0; }
.main-navigation--collapsed .main-navigation__sections { padding-inline: 8px; }
.main-navigation--collapsed .main-navigation__group + .main-navigation__group-title + .main-navigation__group { margin-top: 10px; }
@media (max-height: 720px) {
  .main-navigation__item { height: 33px; }
  .main-navigation__brand { height: 58px; }
}
@media (max-height: 645px) {
  .main-navigation__brand { height: 48px; }
  .main-navigation__item { height: 30px; font-size: 13px; }
  .main-navigation__group-title { margin-block: 7px 3px; }
}
@media (forced-colors: active) {
  .main-navigation__item[aria-current="page"] { border: 2px solid Highlight; }
}
</style>
