<script setup lang="ts">
import { computed, ref } from 'vue';
import BaseSelect from '@/components/Common/BaseSelect.vue';
import type { Bot } from '../accounts';
const props = defineProps<{ bot: Bot }>();
const execution = ref(props.bot.run);
const events = computed(() =>
  props.bot.history.filter((line) =>
    new RegExp('Execution 0*' + execution.value + '(?![0-9])').test(line),
  ),
);
</script>
<template>
  <label
    >Bot Execution<BaseSelect
      v-model:value="execution"
      :input-props="{ 'aria-label': 'Bot Execution' }"
      :options="
        Array.from({ length: bot.run }, (_, i) => ({
          label: 'Execution ' + (bot.run - i),
          value: bot.run - i,
        }))
      "
  /></label>
  <ul v-if="events.length"
    ><li
      v-for="event in events"
      :key="event"
      >{{ event }}</li
    ></ul
  >
  <p v-else>No event detail in this sample.</p>
</template>
