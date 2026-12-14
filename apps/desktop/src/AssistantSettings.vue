<script setup lang="ts">
import { computed, onBeforeUnmount, onMounted, ref, watch } from 'vue'
import { getModelSettings, type ModelSettings } from './workspace'
import { readAssistantPreferences, saveAssistantPreferences } from './assistantPreferences'

const emit = defineEmits<{ models: [] }>()

const preferences = ref(readAssistantPreferences())
const storageFailed = ref(false)
const modelSettings = ref<ModelSettings | null>(null)
const modelLoading = ref(true)
const modelError = ref(false)

const questionModel = computed(() => {
  if (modelLoading.value) return '正在读取…'
  if (modelError.value) return '无法读取，请打开模型设置查看'
  const id = modelSettings.value?.assignments.question
  if (!id) return '跟随 CC Switch 兼容配置'
  const profile = modelSettings.value?.profiles.find(item => item.id === id)
  return profile ? `${profile.name} · ${profile.model}` : '所选配置不可用，请打开模型设置'
})

async function loadModelSettings(): Promise<void> {
  try {
    modelSettings.value = await getModelSettings()
    modelError.value = false
  } catch {
    modelError.value = true
  } finally {
    modelLoading.value = false
  }
}

watch(preferences, () => {
  storageFailed.value = !saveAssistantPreferences(preferences.value)
}, { deep: true })

onMounted(() => {
  window.addEventListener('zhiji:model-settings-changed', loadModelSettings)
  void loadModelSettings()
})

onBeforeUnmount(() => {
  window.removeEventListener('zhiji:model-settings-changed', loadModelSettings)
})
</script>

<template>
  <section class="assistant-settings" aria-labelledby="assistant-settings-title">
    <p class="assistant-settings__intro">
      「问问知迹」对话面板只保留提问和发送。以下默认值在这里统一设置；联网参考和检索关键词仍属于单次提问的来源，
      在对话面板的「添加来源」中按需选择。
    </p>

    <div class="assistant-settings__group">
      <h3 id="assistant-settings-title">问问知迹默认值</h3>
      <label class="assistant-setting">
        <input v-model="preferences.redact" type="checkbox" />
        <span>
          <strong>发送前脱敏</strong>
          <small>默认开启。替换邮箱、手机号、身份证号和常见密钥；发送预览仍会显示实际脱敏后的内容。</small>
        </span>
      </label>
      <label class="assistant-setting">
        <input v-model="preferences.includeHistory" type="checkbox" />
        <span>
          <strong>附带最近历史</strong>
          <small>多轮对话默认带入最近的问答，发送预览中会列出实际附带的历史。</small>
        </span>
      </label>
      <label class="assistant-setting">
        <input v-model="preferences.stream" type="checkbox" />
        <span>
          <strong>普通对话流式显示生成进度</strong>
          <small>仅影响「仅对话」模式；资料库对话仍按完整回答返回。</small>
        </span>
      </label>
      <p v-if="!preferences.redact" class="assistant-settings__warning" role="note">
        已关闭发送前脱敏：发送预览会把将原样发送的内容展示给你确认。
      </p>
    </div>

    <div class="assistant-settings__group">
      <h3>问问知迹默认模型</h3>
      <p class="assistant-settings__model">当前：{{ questionModel }}</p>
      <div class="assistant-settings__actions">
        <button type="button" class="button" @click="emit('models')">打开模型设置</button>
        <small>在「按任务使用的默认模型 → 问答与对话」中调整。</small>
      </div>
    </div>

    <p v-if="storageFailed" class="assistant-settings__warning" role="alert">
      本机存储不可用，这些默认值仅在本次运行中生效。
    </p>
    <p v-else class="assistant-settings__hint">这些默认值保存在本机，下一次打开「问问知迹」时生效。</p>
  </section>
</template>

<style scoped>
.assistant-settings {
  display: grid;
  gap: 14px;
}

.assistant-settings__intro {
  margin: 0;
  color: var(--muted);
  font-size: 12px;
  line-height: 1.65;
}

.assistant-settings__group {
  display: grid;
  gap: 10px;
  padding: 14px;
  border: 1px solid var(--line);
  border-radius: 12px;
  background: var(--paper);
}

.assistant-settings__group h3 {
  margin: 0;
  font-size: 14px;
}

.assistant-setting {
  display: flex;
  align-items: flex-start;
  gap: 8px;
  cursor: pointer;
}

.assistant-setting input {
  flex: none;
  margin: 3px 0 0;
}

.assistant-setting span {
  display: grid;
  gap: 2px;
  min-width: 0;
}

.assistant-setting strong {
  font-size: 13px;
  font-weight: 650;
}

.assistant-setting small,
.assistant-settings__actions small {
  color: var(--muted);
  font-size: 11px;
  line-height: 1.55;
}

.assistant-settings__model {
  margin: 0;
  font-size: 13px;
  overflow-wrap: anywhere;
}

.assistant-settings__actions {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 8px 10px;
}

.assistant-settings__warning {
  margin: 0;
  color: var(--warning);
  font-size: 12px;
  line-height: 1.55;
}

.assistant-settings__hint {
  margin: 0;
  color: var(--muted);
  font-size: 11px;
}
</style>
