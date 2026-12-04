<script setup lang="ts">
import { computed, type FunctionDirective } from 'vue';
import BaseTimePicker from '@/components/Common/BaseTimePicker.vue';

const props = defineProps<{ value: string; label: string; id?: string }>();
// Naive UI applies component attributes to the wrapper around its editable input.
const vInputLabel: FunctionDirective<
  HTMLElement,
  { label: string; id?: string }
> = (root, { value }) => {
  const input = root.querySelector('input');
  if (!input) return;
  input.setAttribute('aria-label', value.label);
  if (value.id) input.id = value.id;
  else input.removeAttribute('id');
};
const emit = defineEmits<{ 'update:value': [string | null] }>();
const displayTime = computed(() =>
  /^(?:[01]\d|2[0-3]):[0-5]\d$/.test(props.value) ? props.value : null,
);
</script>
<template>
  <BaseTimePicker
    :formatted-value="displayTime"
    format="HH:mm"
    value-format="HH:mm"
    v-input-label="{ label, id }"
    @update:formatted-value="emit('update:value', $event)"
  />
</template>
