<script setup lang="ts">
import { computed, onMounted, onBeforeUnmount, ref } from 'vue';
import { NButton, NPopover, NIcon, NTag, NFormItem } from 'naive-ui';
import ChevronDownOutline from '@vicons/ionicons5/es/ChevronDownOutline';
import BaseSelect from '@/components/Common/BaseSelect.vue';
import { fetchAccounts } from '@/api/brokerClient';
import type { ViewedAccount } from '@/types/brokerContracts';
import { useMarketsStore } from '@/stores/marketsStore';
import { wsService } from '@/utils/websocketService';

const props = defineProps<{
  account: {
    accountId: string;
    environment: string;
    broker: string;
    equity: string;
    currency: string | null;
  } | null;
  stale: boolean;
  amount: (value: string | null) => string;
}>();
const markets = useMarketsStore();
const accounts = ref<ViewedAccount[]>([]);
const error = ref(false);
let request: AbortController | undefined;
async function load(workspace?: AbortSignal) {
  const previous = markets.viewed;
  request?.abort();
  request = new AbortController();
  const signal = workspace
    ? AbortSignal.any([workspace, request.signal])
    : request.signal;
  try {
    const list = await fetchAccounts(signal);
    if (signal.aborted || previous !== markets.viewed) return;
    accounts.value = list;
    const selected = previous
      ? list.find(
          (item) =>
            item.account_id === previous.account_id &&
            item.environment === previous.environment,
        )
      : list[0];
    if (selected)
      markets.selectAccount({
        ...selected,
        broker_name: selected.broker_name ?? previous?.broker_name ?? null,
        mode: selected.mode ?? previous?.mode ?? null,
      });
    error.value = !selected;
  } catch {
    if (signal.aborted || previous !== markets.viewed) return;
    error.value = true;
  }
  if (error.value && previous)
    markets.selectAccount({ ...previous, ready: false, can_trade: false });
}
defineExpose({ load });
onMounted(() => {
  void load();
  wsService.on('ready', load);
});
onBeforeUnmount(() => {
  request?.abort();
  wsService.off('ready', load);
});
function select(id: string) {
  const item = accounts.value.find((row) => row.account_id === id);
  if (item) markets.selectAccount(item);
}
const title = (label: string) =>
  label[0].toUpperCase() + label.slice(1).toLowerCase();
function identity(row: ViewedAccount) {
  return [
    row.broker_name || 'cTrader',
    row.account_id,
    title(row.environment),
  ].join(' · ');
}
const label = computed(() =>
  markets.viewed
    ? identity(markets.viewed)
    : props.account
      ? [
          props.account.broker,
          props.account.accountId,
          title(props.account.environment),
        ].join(' · ')
      : 'Viewed account',
);
const equityLabel = computed(() => (props.stale ? 'Stale equity' : 'Equity'));
const accessibleName = computed(() => {
  const account = props.account;
  if (!account) return label.value;
  return `${label.value}, ${equityLabel.value} ${account.equity} ${account.currency ?? ''}`.trim();
});
const options = computed(() =>
  accounts.value.map((row) => ({
    value: row.account_id,
    label: identity(row) + ' · ' + (row.mode ? title(row.mode) : 'Unavailable'),
  })),
);
</script>
<template>
  <n-popover
    trigger="click"
    placement="top-end"
    :width="278"
  >
    <template #trigger>
      <n-button
        quaternary
        size="small"
        :aria-label="accessibleName"
        class="viewed-trigger"
      >
        <span class="account-trigger">
          <span>{{ label }}</span>
          <template v-if="account">
            <span class="equity-label">{{ equityLabel }}</span>
            <strong>{{
              account.currency === 'USD'
                ? '$' + amount(account.equity)
                : amount(account.equity) + ' ' + (account.currency ?? '')
            }}</strong>
          </template>
        </span>
        <n-icon :component="ChevronDownOutline" />
      </n-button>
    </template>
    <n-form-item
      label="Viewed account"
      :show-feedback="false"
    >
      <BaseSelect
        aria-label="Viewed account"
        :value="markets.viewed?.account_id"
        size="small"
        :options="options"
        @update:value="select"
      />
    </n-form-item>
    <n-tag
      v-if="markets.viewed?.mode"
      size="small"
      :bordered="false"
      >{{ title(markets.viewed.mode) }}</n-tag
    >
    <n-button
      v-if="error"
      size="small"
      @click="load()"
      >Reload accounts</n-button
    >
  </n-popover>
</template>
<style scoped>
.viewed-trigger {
  min-width: 0;
}
.viewed-trigger :deep(.n-button__content) {
  min-width: 0;
  gap: 6px;
}
</style>
