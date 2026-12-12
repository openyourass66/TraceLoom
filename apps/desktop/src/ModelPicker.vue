<script setup lang="ts">
import { onMounted, ref } from 'vue'
import { getModelSettings, type ModelSettings, type ModelTask } from './workspace'

defineProps<{ modelValue: string; task: ModelTask; disabled: boolean }>()
const emit = defineEmits<{ 'update:modelValue': [string] }>()
const settings = ref<ModelSettings | null>(null)

onMounted(async () => {
  try {
    settings.value = await getModelSettings()
  } catch {
    // The provider preview reports unavailable settings through its normal error state.
  }
})
</script>

<template>
  <label v-if="settings?.profiles.length" class="model-picker">
    <span>本次模型</span>
    <select :value="modelValue" :disabled="disabled" @change="emit('update:modelValue', ($event.target as HTMLSelectElement).value)">
      <option value="">任务默认模型</option>
      <option value="cc-switch">CC Switch · DeepSeek</option>
      <option v-for="profile in settings.profiles" :key="profile.id" :value="profile.id">{{ profile.name }}</option>
    </select>
  </label>
</template>

<style scoped>
.model-picker { display: flex; align-items: center; flex-wrap: wrap; gap: .5rem; }
</style>
