<script setup lang="ts">
const form = defineModel<{ endpoint: string, key: string, model: string }>({ required: true })
defineProps<{ models: string[], local: boolean, reuseKey: boolean, busy: boolean }>()
defineEmits<{ fetch: [], manual: [] }>()
</script>

<template>
  <label>
    <span>API 地址</span>
    <input v-model="form.endpoint" type="url" required maxlength="400" spellcheck="false" placeholder="https://example.com/v1" />
  </label>
  <label v-if="!local">
    <span>API 密钥</span>
    <input v-model="form.key" type="password" autocomplete="new-password" :required="!reuseKey"
      maxlength="2560" :placeholder="reuseKey ? '留空沿用已保存的密钥' : '粘贴 API Key'" />
  </label>
  <div class="model">
    <label>
      <span>模型</span>
      <select v-if="models.length" :value="models.includes(form.model) ? form.model : ''"
        required @change="form.model = ($event.target as HTMLSelectElement).value">
        <option disabled value="">选择模型</option>
        <option v-for="id in models" :key="id" :value="id">{{ id }}</option>
      </select>
      <input v-else v-model="form.model" required maxlength="200" spellcheck="false" placeholder="输入模型名称或从列表选择" />
    </label>
    <button v-if="models.length" type="button" class="button" @click="$emit('manual')">手动输入</button>
    <button v-else type="button" class="button" :disabled="busy || !form.endpoint.trim() || !(local || reuseKey || form.key.trim())"
      @click="$emit('fetch')">获取模型</button>
  </div>
</template>

<style scoped>
label { display: grid; min-width: 0; gap: 6px; }
span { font-size: 12px; font-weight: 600; color: var(--text); }
input, select {
  width: 100%;
  min-width: 0;
  padding: 8px 11px;
  border: 1px solid var(--line);
  border-radius: 8px;
  background: var(--surface);
  color: var(--text);
  font-size: 13px;
}
.model { display: grid; grid-template-columns: minmax(0, 1fr) auto; gap: 8px; align-items: end; }
</style>
