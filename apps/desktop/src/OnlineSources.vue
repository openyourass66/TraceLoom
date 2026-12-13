<script setup lang="ts">
import { ref, watch } from 'vue'
import { invoke } from '@tauri-apps/api/core'

interface Hit { id: string; title: string; url: string; text: string }
defineProps<{ disabled: boolean }>()
const ids = defineModel<string[]>({ required: true })
const source = ref('zh')
const query = ref('')
const hits = ref<Hit[]>([])
const loading = ref(false)
const notice = ref('')

function clear() {
  ids.value = []
  hits.value = []
  notice.value = ''
}
watch([source, query], clear)

async function lookup() {
  if (loading.value || !query.value.trim()) return
  clear()
  loading.value = true
  try {
    hits.value = await invoke<Hit[]>('workspace_extension', {
      action: 'web', data: { source: source.value, query: query.value.trim() },
    })
    if (!hits.value.length) notice.value = '没有匹配结果，请换个检索词。'
  } catch {
    notice.value = source.value === 'url'
      ? '无法提取网页。请检查公网地址、网络和正文格式。'
      : '暂时无法连接维基百科，请检查网络或改用公开网址。'
  } finally {
    loading.value = false
  }
}
</script>

<template>
  <details class="online">
    <summary>联网参考{{ ids.length ? ' · 已选 ' + ids.length + ' 条' : '（可选）' }}</summary>
    <p>搜索只向维基百科发送脱敏后的检索词。读取网页会直接访问所填网址，请勿输入含密钥的链接。勾选的摘录会进入发送预览，标题和网址会保存在对话中。</p>
    <fieldset :disabled="disabled || loading">
      <div class="lookup">
        <select v-model="source" aria-label="联网来源">
          <option value="zh">中文维基百科</option>
          <option value="en">英文维基百科</option>
          <option value="url">公开网址</option>
        </select>
        <input v-model="query" :maxlength="source === 'url' ? 2048 : 150" aria-label="联网检索词或网址"
          :placeholder="source === 'url' ? 'https://…' : '输入独立检索词'" @keydown.enter.prevent="lookup">
        <button class="button" type="button" :disabled="!query.trim()" @click="lookup">{{ loading ? '读取中…' : source === 'url' ? '读取网页' : '搜索' }}</button>
      </div>
      <p v-if="notice" role="status">{{ notice }}</p>
      <p v-if="hits.length">最多选 3 条，结果在 10 分钟内有效。</p>
      <label v-for="hit in hits" :key="hit.id">
        <input v-model="ids" type="checkbox" :value="hit.id" :disabled="ids.length >= 3 && !ids.includes(hit.id)">
        {{ hit.title || '网页正文' }}
        <small>{{ hit.url }}</small>
        <span>{{ hit.text }}</span>
      </label>
    </fieldset>
  </details>
</template>

<style scoped>
.online { font-size: .9rem; overflow-wrap: anywhere; }
summary, label { cursor: pointer; }
fieldset { border: none; margin: 0; padding: 0; min-width: 0; }
.lookup { display: flex; gap: .4rem; flex-wrap: wrap; }
.lookup input { flex: 1; min-width: 8rem; }
.lookup input, select { padding: .4rem; color: inherit; background: inherit; border: 1px solid currentColor; border-radius: 5px; }
label, small, span { display: block; margin-top: .4rem; }
label { padding: .5rem 0; }
span { max-height: 7rem; overflow: auto; white-space: pre-wrap; }
</style>
