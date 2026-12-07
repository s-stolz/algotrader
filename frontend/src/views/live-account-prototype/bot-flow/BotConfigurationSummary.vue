<script setup lang="ts">
import type { Account, Bot } from '../accounts';
import { configurationRows } from './review';
defineProps<{ account: Account; bot: Bot }>();
</script>
<template>
  <dl class="flow-facts">
    <template
      v-for="([label, value], index) in configurationRows(account, bot)"
      :key="index"
    >
      <dt>{{ label }}</dt
      ><dd>{{ value }}</dd>
    </template>
  </dl>
</template>
