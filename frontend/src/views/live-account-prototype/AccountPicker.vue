<script setup lang="ts">
import { computed } from 'vue';
import {
  NPopover,
  NButton,
  NIcon,
  NTag,
  NCollapse,
  NCollapseItem,
  NFormItem,
} from 'naive-ui';
import ChevronDownOutline from '@vicons/ionicons5/es/ChevronDownOutline';
import StatusTag from './StatusTag.vue';
import BaseSelect from '@/components/Common/BaseSelect.vue';
import { type Account, format } from './accounts';
const props = defineProps<{ accounts: Account[]; equity: number }>();
const index = defineModel<number>('index', { required: true });
const outcome = defineModel<string>('outcome', { required: true });
defineEmits<{ reset: [] }>();
const account = computed(() => props.accounts[index.value]);
const options = (items: string[]) =>
  items.map((value) => ({ value, label: value }));
const states = {
  Ready: {
    tone: 'success',
    detail:
      'The account is connected and its balances, positions and pending orders are current.',
  },
  Disconnected: {
    tone: 'error',
    detail:
      'Last account snapshot at 09:42:18 UTC. Values are stale and trading controls are unavailable until reconnection.',
  },
  'Monitoring only': {
    tone: 'info',
    detail:
      'This account can be viewed. Trading permission is required to start a Bot, close a position or cancel an order.',
  },
  'Checking ownership': {
    tone: 'warning',
    detail:
      'Account values are current. Bot ownership is being reconciled before affected commands can resume.',
  },
} as const;
</script>
<template>
  <StatusTag
    :label="account.connection"
    v-bind="states[account.connection]"
  />
  <n-popover
    trigger="click"
    placement="top-end"
    :width="278"
  >
    <template #trigger
      ><n-button
        quaternary
        size="small"
        class="account-trigger"
        aria-label="Viewed account and equity"
      >
        <span class="account-identity">{{ account.identity }}</span
        ><span class="equity-label">{{
          account.connection === 'Disconnected' ? 'Stale equity' : 'Equity'
        }}</span
        ><strong>${{ format(equity) }}</strong
        ><n-icon :component="ChevronDownOutline" /> </n-button
    ></template>
    <n-form-item
      label="Viewed account"
      :show-feedback="false"
      ><BaseSelect
        v-model:value="index"
        size="small"
        :options="
          accounts.map((item, i) => ({ label: item.identity, value: i }))
        "
    /></n-form-item>
    <div class="account-facts"
      ><n-tag
        size="small"
        :bordered="false"
        >{{ account.mode }}</n-tag
      ></div
    >
    <n-collapse
      ><n-collapse-item
        title="Simulation"
        name="simulation"
      >
        <n-form-item
          label="Connection"
          :show-feedback="false"
          ><BaseSelect
            v-model:value="account.connection"
            size="small"
            :options="
              options([
                'Ready',
                'Disconnected',
                'Checking ownership',
                'Monitoring only',
              ])
            "
        /></n-form-item>
        <n-form-item
          label="Command outcome"
          :show-feedback="false"
          ><BaseSelect
            v-model:value="outcome"
            size="small"
            :options="options(['Confirm', 'Reject', 'Unknown'])"
        /></n-form-item>
        <n-button
          size="small"
          @click="$emit('reset')"
          >Reset simulated account</n-button
        >
      </n-collapse-item></n-collapse
    >
  </n-popover>
</template>
