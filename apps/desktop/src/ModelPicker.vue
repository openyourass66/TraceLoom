<script setup lang="ts">
import { computed, onMounted, ref } from 'vue'
import { getModelSettings, type ModelSettings, type ModelTask } from './workspace'

const props = defineProps<{ modelValue: string; task: ModelTask; disabled: boolean }>()
const emit = defineEmits<{ 'update:modelValue': [string] }>()
const settings = ref<ModelSettings | null>(null)

const fallback = computed(() => {
  const config = settings.value
  const id = config?.fallbacks?.[props.task]
  if (!config || !id || id === (props.modelValue || config.assignments[props.task])) return null
  return config.profiles.find(profile => profile.id === id)
})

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
      <option value="">{{ settings.assignments[task] ? '任务默认模型' : '未配置默认模型' }}</option>
      <option v-for="profile in settings.profiles" :key="profile.id" :value="profile.id">{{ profile.name }}</option>
    </select>
  </label>
  <span v-else-if="settings">尚未配置模型。</span>
  <button v-if="fallback" class="button" type="button" :disabled="disabled"
    @click="emit('update:modelValue', fallback.id)">
    切换到备用模型 · {{ fallback.name }}
  </button>
</template>

<style scoped>
.model-picker { display: flex; align-items: center; flex-wrap: wrap; gap: .5rem; }
</style>
