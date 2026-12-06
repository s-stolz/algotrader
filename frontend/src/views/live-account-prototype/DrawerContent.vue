<script setup lang="ts">
import BotPanel from './BotPanel.vue';
import ExposurePanel from './ExposurePanel.vue';
import BacktestHistory from './BacktestHistory.vue';
import BaseDataTable from '@/components/Common/BaseDataTable.vue';
import { type Account, format } from './accounts';
defineProps<{ account: Account; section: string; outcome: string }>();
</script>
<template>
  <BacktestHistory v-if="section === 'Trades'"
    ><slot name="trades"
  /></BacktestHistory>
  <div
    v-else
    class="drawer-scroll"
  >
    <p
      v-if="account.connection === 'Disconnected'"
      class="notice"
      >Disconnected · Last snapshot at 09:42:18 UTC. Trading controls are
      unavailable.</p
    >
    <p
      v-else-if="account.connection === 'Monitoring only'"
      class="notice"
      >Monitoring only · Trading permission is required for account actions.</p
    >
    <BotPanel
      v-if="section === 'Bot'"
      :account="account"
      :outcome="outcome"
    />
    <BaseDataTable
      v-else-if="section === 'Deals'"
      size="small"
      :scroll-x="620"
      ><thead
        ><tr
          ><th>Time (UTC)</th><th>Instrument</th><th>Side</th
          ><th class="num">Filled units</th><th>Position</th><th>Origin</th></tr
        ></thead
      ><tbody
        ><tr
          v-for="(deal, i) in account.deals"
          :key="i"
          ><td>{{ deal.time }}</td
          ><td>{{ deal.symbol }}</td
          ><td>{{ deal.side }}</td
          ><td class="num">{{ format(deal.units) }}</td
          ><td>{{ deal.position }}</td
          ><td>{{ deal.origin }}</td></tr
        ></tbody
      ></BaseDataTable
    >
    <ExposurePanel
      v-else
      :key="section"
      :tab="section"
      :account="account"
      :outcome="outcome"
    />
  </div>
</template>
