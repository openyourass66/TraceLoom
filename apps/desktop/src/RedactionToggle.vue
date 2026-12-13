<script setup lang="ts">
const props = defineProps<{ modelValue: boolean; disabled: boolean }>()
const emit = defineEmits<{ 'update:modelValue': [boolean] }>()

function update(event: Event): void {
  emit('update:modelValue', (event.target as HTMLInputElement).checked)
}
</script>

<template>
  <label class="redaction-toggle" :class="{ 'redaction-toggle--off': !props.modelValue }">
    <input
      type="checkbox"
      :checked="props.modelValue"
      :disabled="props.disabled"
      @change="update"
    />
    <span class="redaction-toggle__text">
      <strong>发送前脱敏</strong>
      <span v-if="props.modelValue">
        用标记替换识别到的邮箱、大陆手机号、18 位身份证号和常见的 sk- 密钥、Bearer 令牌。
      </span>
      <span v-else class="redaction-toggle__warning">
        已关闭脱敏。确认后将原样发送预览中的内容。
      </span>
    </span>
  </label>
</template>

<style scoped>
.redaction-toggle {
  display: flex;
  align-items: flex-start;
  gap: 6px;
  min-width: 0;
  padding: 6px 8px;
  border: 1px solid var(--line);
  border-radius: 4px;
  background: var(--sidebar);
  font-size: 12px;
  line-height: 1.5;
  cursor: pointer;
}
.redaction-toggle input {
  flex: none;
  margin: 2px 0 0;
}
.redaction-toggle__text {
  display: flex;
  flex-wrap: wrap;
  gap: 2px 6px;
  min-width: 0;
}
.redaction-toggle__text strong {
  font-weight: 650;
}
.redaction-toggle__text span {
  color: var(--muted);
  overflow-wrap: anywhere;
}
.redaction-toggle--off {
  border-color: var(--warning-line);
  background: var(--warning-bg);
}
.redaction-toggle--off .redaction-toggle__warning {
  color: var(--warning);
}
</style>
