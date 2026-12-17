<script setup lang="ts">
import { ref, watch } from 'vue'
import { readAssistantPreferences, saveAssistantPreferences } from './assistantPreferences'
import ToggleSwitch from './ToggleSwitch.vue'

const preferences = ref(readAssistantPreferences())
const storageFailed = ref(false)

watch(preferences, () => {
  storageFailed.value = !saveAssistantPreferences(preferences.value)
}, { deep: true })
</script>

<template>
  <section class="assistant-card" aria-labelledby="assistant-settings-title">
    <div class="assistant-card__head">
      <h3 id="assistant-settings-title">问答偏好</h3>
      <p>控制「问问知迹」对话时的默认隐私与交互选项。</p>
    </div>

    <label class="assistant-setting">
      <span>
        <strong>发送前脱敏</strong>
        <small>发送前自动替换邮箱、手机号、身份证号和常见密钥。</small>
      </span>
      <ToggleSwitch v-model="preferences.redact" />
    </label>

    <label class="assistant-setting">
      <span>
        <strong>附带最近历史</strong>
        <small>多轮对话时默认带入最近的上下文问答。</small>
      </span>
      <ToggleSwitch v-model="preferences.includeHistory" />
    </label>

    <label class="assistant-setting">
      <span>
        <strong>流式显示回复</strong>
        <small>在「仅对话」模式下实时流式输出生成内容。</small>
      </span>
      <ToggleSwitch v-model="preferences.stream" />
    </label>

    <label class="assistant-setting">
      <span>
        <strong>允许联网检索</strong>
        <small>开启后模型可在需要时检索公开网页，提问内容会发往对应服务商。</small>
      </span>
      <ToggleSwitch v-model="preferences.web" />
    </label>

    <p v-if="!preferences.redact" class="assistant-warning" role="note">
      已关闭发送前脱敏：问题与引用内容将原样发往模型服务商。
    </p>
    <p v-if="storageFailed" class="assistant-warning" role="alert">
      本机存储不可用，偏好设置仅在本次运行中生效。
    </p>
  </section>
</template>

<style scoped>
.assistant-card {
  display: grid;
  gap: 14px;
  padding: 18px 20px;
  border: 1px solid var(--line);
  border-radius: 14px;
  background: var(--paper, var(--surface));
}

.assistant-card__head h3 {
  margin: 0;
  font-size: 14px;
  font-weight: 650;
  color: var(--text);
}

.assistant-card__head p {
  margin: 4px 0 0;
  color: var(--muted);
  font-size: 12px;
  line-height: 1.5;
}

.assistant-setting {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 16px;
  padding-top: 12px;
  border-top: 1px solid color-mix(in srgb, var(--line) 75%, transparent);
  cursor: pointer;
}

.assistant-card__head + .assistant-setting {
  padding-top: 2px;
  border-top: 0;
}

.assistant-setting span {
  display: grid;
  gap: 2px;
  min-width: 0;
}

.assistant-setting strong {
  font-size: 13px;
  font-weight: 600;
  color: var(--text);
}

.assistant-setting small {
  color: var(--muted);
  font-size: 12px;
  line-height: 1.5;
}

.assistant-warning {
  margin: 0;
  color: var(--warning, #a65c17);
  font-size: 12px;
  line-height: 1.5;
}
</style>
