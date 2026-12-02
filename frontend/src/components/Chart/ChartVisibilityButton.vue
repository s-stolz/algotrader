<template>
  <n-button
    text
    circle
    :title="label"
    :aria-label="label"
    @click="$emit('toggle')"
  >
    <n-icon size="20"
      ><component :is="hidden ? EyeOffOutline : EyeOutline"
    /></n-icon>
  </n-button>
</template>

<script setup lang="ts">
import { computed } from 'vue';
import { NButton, NIcon } from 'naive-ui';
import EyeOutline from '@vicons/ionicons5/es/EyeOutline';
import EyeOffOutline from '@vicons/ionicons5/es/EyeOffOutline';

const props = defineProps<{ hidden?: boolean; subject: string }>();
defineEmits<{ toggle: [] }>();
const label = computed(
  () => `${props.hidden ? 'Show' : 'Hide'} ${props.subject}`,
);
</script>
