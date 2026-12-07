<script setup lang="ts">
import { computed, ref } from 'vue';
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
    >Bot Execution<select v-model.number="execution"
      ><option
        v-for="n in bot.run"
        :value="bot.run - n + 1"
        :key="n"
        >Execution {{ bot.run - n + 1 }}</option
      ></select
    ></label
  >
  <ul v-if="events.length"
    ><li
      v-for="event in events"
      :key="event"
      >{{ event }}</li
    ></ul
  >
  <p v-else>No event detail in this sample.</p>
</template>
