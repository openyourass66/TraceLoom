<script setup lang="ts">
withDefaults(defineProps<{ disabled?: boolean }>(), { disabled: false })
const model = defineModel<boolean>({ required: true })
</script>

<template>
  <span class="toggle-switch">
    <input v-model="model" type="checkbox" :disabled="disabled" />
    <span class="toggle-switch__track" aria-hidden="true"></span>
  </span>
</template>

<style scoped>
.toggle-switch {
  position: relative;
  display: inline-flex;
  align-items: center;
  flex: none;
}

.toggle-switch input {
  position: absolute;
  opacity: 0;
  width: 40px;
  height: 22px;
  margin: 0;
  cursor: pointer;
}

.toggle-switch input:disabled {
  cursor: not-allowed;
}

.toggle-switch__track {
  position: relative;
  width: 40px;
  height: 22px;
  border-radius: 99px;
  background: color-mix(in srgb, var(--line) 90%, var(--muted));
  transition: background 0.16s ease;
}

.toggle-switch__track::after {
  content: '';
  position: absolute;
  top: 2px;
  left: 2px;
  width: 18px;
  height: 18px;
  border-radius: 50%;
  background: #fff;
  box-shadow: 0 1px 3px rgb(0 0 0 / 22%);
  transition: transform 0.16s ease;
}

.toggle-switch input:checked + .toggle-switch__track {
  background: var(--accent);
}

.toggle-switch input:checked + .toggle-switch__track::after {
  transform: translateX(18px);
}

.toggle-switch input:focus-visible + .toggle-switch__track {
  outline: 2px solid var(--accent);
  outline-offset: 2px;
}
</style>