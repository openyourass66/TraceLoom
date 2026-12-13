<script setup lang="ts">
import { computed, nextTick, onMounted, ref } from 'vue'

const props = defineProps<{ mode: 'create' | 'restore' }>()
const emit = defineEmits<{ confirm: [password: string]; close: [] }>()

const dialog = ref<HTMLDialogElement | null>(null)
const passwordInput = ref<HTMLInputElement | null>(null)
const password = ref('')
const confirmation = ref('')
const error = ref('')

const title = computed(() => (props.mode === 'create' ? '加密备份' : '从加密备份恢复'))
const confirmLabel = computed(() => (props.mode === 'create' ? '创建加密备份' : '恢复加密备份'))

function characterCount(value: string): number {
  return Array.from(value).length
}

function clearSecrets(): void {
  password.value = ''
  confirmation.value = ''
  error.value = ''
}

function close(): void {
  clearSecrets()
  dialog.value?.close()
}

function submit(): void {
  const value = password.value
  const length = characterCount(value)
  if (props.mode === 'create') {
    if (length < 10 || length > 256) {
      error.value = '密码需为 10-256 个字符。'
      return
    }
    if (value !== confirmation.value) {
      error.value = '两次输入的密码不一致。'
      return
    }
  } else if (length < 1 || length > 256) {
    error.value = '请输入 1-256 个字符的密码。'
    return
  }
  clearSecrets()
  emit('confirm', value)
}

onMounted(() => {
  dialog.value?.showModal()
  void nextTick(() => passwordInput.value?.focus())
})
</script>

<template>
  <Teleport to="body">
    <dialog ref="dialog" class="confirmation-dialog backup-password-dialog" aria-labelledby="backup-password-title"
      @cancel="clearSecrets" @close="emit('close')">
      <header class="dialog__header">
        <h2 id="backup-password-title">{{ title }}</h2>
        <button type="button" class="button" @click="close">取消</button>
      </header>
      <div class="dialog__body backup-password-body">
        <template v-if="mode === 'create'">
          <p>备份将保存为 .zjb 加密文件。忘记密码后无法恢复，请妥善保管。</p>
        </template>
        <template v-else>
          <p>请输入备份密码，再选择 .zjb 文件和恢复位置。</p>
        </template>
        <label class="backup-password-field">
          <span>密码</span>
          <input ref="passwordInput" v-model="password" type="password"
            :autocomplete="mode === 'create' ? 'new-password' : 'current-password'" spellcheck="false"
            @input="error = ''" @keydown.enter.prevent="submit" />
        </label>
        <label v-if="mode === 'create'" class="backup-password-field">
          <span>确认密码</span>
          <input v-model="confirmation" type="password" autocomplete="new-password" spellcheck="false"
            @input="error = ''" @keydown.enter.prevent="submit" />
        </label>
        <p class="backup-password-hint">
          {{ mode === 'create' ? '密码为 10-256 个字符，可包含空格。' : '密码为 1-256 个字符，可包含空格。' }}
        </p>
        <p>密码仅保护备份文件。恢复后的资料库以普通文件保存。</p>
        <p v-if="error" role="alert">{{ error }}</p>
        <div class="backup-password-actions">
          <button type="button" class="button button--primary" @click="submit">{{ confirmLabel }}</button>
          <button type="button" class="button" @click="close">取消</button>
        </div>
      </div>
    </dialog>
  </Teleport>
</template>

<style scoped>
.backup-password-dialog { width: min(460px, calc(100% - 32px)); }
.backup-password-body { display: grid; gap: .65rem; }
.backup-password-field { display: grid; gap: .3rem; }
.backup-password-field span { color: var(--muted); font-size: 13px; }
.backup-password-field input { min-height: 32px; padding: 3px 7px; border: 1px solid var(--border); border-radius: 4px; background: var(--surface); }
.backup-password-hint { color: var(--muted); font-size: 13px; }
.backup-password-actions { display: flex; flex-wrap: wrap; gap: .5rem; margin-top: .25rem; }
</style>
