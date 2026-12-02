<template>
  <n-button
    text
    circle
    class="chart-visibility-button"
    style="--n-text-color-focus: var(--n-text-color)"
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

<style scoped>
.chart-visibility-button:focus-visible {
  outline: 2px solid var(--design-color-interactive);
  outline-offset: 2px;
}
</style>
