<script setup lang="ts">
import { ref } from 'vue';
import { NTag, NPopover } from 'naive-ui';
defineProps<{
  label: string;
  detail: string;
  tone: 'default' | 'success' | 'warning' | 'info' | 'error';
}>();
const visible = ref(false);
</script>
<template>
  <n-popover
    trigger="manual"
    placement="top"
    :show="visible"
    :width="244"
    @clickoutside="visible = false"
  >
    <template #trigger>
      <n-tag
        size="small"
        round
        :bordered="false"
        :type="tone"
        role="button"
        tabindex="0"
        :aria-label="label + '. ' + detail"
        :aria-expanded="visible"
        class="status-tag"
        @mouseenter="visible = true"
        @mouseleave="visible = false"
        @focus="visible = true"
        @blur="visible = false"
        @click="visible = true"
        @keydown.enter.prevent="visible = true"
        @keydown.space.prevent="visible = true"
        @keydown.esc.stop="visible = false"
        >{{ label }}</n-tag
      >
    </template>
    {{ detail }}
  </n-popover>
</template>
