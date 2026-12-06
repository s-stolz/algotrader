<script setup lang="ts">
import { NInput } from 'naive-ui';

defineProps<{ value: string; label: string; id?: string }>();
const emit = defineEmits<{ 'update:value': [string | null] }>();
</script>
<template>
  <n-input
    :value="value"
    placeholder=""
    :input-props="{ id, type: 'time', step: 60, 'aria-label': label }"
    @update:value="emit('update:value', $event || null)"
  />
</template>
