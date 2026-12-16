<script setup lang="ts">
import { computed, h, ref, watch, type Component } from 'vue';
import { NButton, NMenu, NIcon, NTable, NEmpty } from 'naive-ui';
import type { MenuOption } from 'naive-ui';
import BriefcaseOutline from '@vicons/ionicons5/es/BriefcaseOutline';
import TimeOutline from '@vicons/ionicons5/es/TimeOutline';
import SwapHorizontalOutline from '@vicons/ionicons5/es/SwapHorizontalOutline';
import HardwareChipOutline from '@vicons/ionicons5/es/HardwareChipOutline';
import BarChartOutline from '@vicons/ionicons5/es/BarChartOutline';
import ChevronDownOutline from '@vicons/ionicons5/es/ChevronDownOutline';
import ChevronUpOutline from '@vicons/ionicons5/es/ChevronUpOutline';
import { useExecutionLogStore } from '@/stores/executionLogStore';

import RefreshOutline from '@vicons/ionicons5/es/RefreshOutline';
import AccountPicker from './AccountPicker.vue';
import { useMarketsStore } from '@/stores/marketsStore';
import { storeToRefs } from 'pinia';
import { useAccount, utc } from './useAccount';
import StatusTag from './StatusTag.vue';
import BacktestHistory from './BacktestHistory.vue';
import RowAction from './RowAction.vue';
import { unresolved, labels } from './useManualActions';
import BotPanel from './bots/BotPanel.vue';
import {
  accountKey,
  botRequest,
  type Bot,
  type Account,
} from './bots/botConfiguration';
import './drawer.css';
const log = useExecutionLogStore();
const picker = ref<InstanceType<typeof AccountPicker>>();
const { viewed: viewedAccount } = storeToRefs(useMarketsStore());
const {
  account,
  connection,
  stale,
  status,
  refresh,
  canActOnRows,
  results,
  submit,
  check,
  botRevision,
} = useAccount(viewedAccount, (signal) => picker.value?.load(signal));
const expanded = defineModel<boolean>({ required: true });
const section = ref('Positions');
const action = computed(() =>
  section.value === 'Positions' ? 'close' : 'cancel',
);
const outcomes = computed(() =>
  results.value.filter((result) => result.action === action.value),
);
const botAccount = ref<Account>();
const viewed = computed(
  () =>
    account.value && account.value.environment + '/' + account.value.accountId,
);
const botTab = computed(() => expanded.value && section.value === 'Bot');
const otherAccount = computed(() =>
  botTab.value &&
  botAccount.value &&
  accountKey(botAccount.value) !== viewed.value
    ? botAccount.value
    : undefined,
);
const rows = computed(() => {
  if (!account.value) return [];
  if (section.value === 'Positions') return account.value.positions;
  if (section.value === 'Pending orders') return account.value.orders;
  return account.value.deals;
});
const pendingOrders = computed(() => section.value === 'Pending orders');
type Origin = { name: string; manager: string; kind?: string; status?: string };
const origins = ref(new Map<string, Origin>());
watch(
  [viewed, botRevision, expanded, section, rows],
  async (_, __, cleanup) => {
    origins.value = new Map();
    const key = viewed.value;
    if (
      !key ||
      !expanded.value ||
      !['Positions', 'Pending orders'].includes(section.value) ||
      !rows.value.length
    )
      return;
    let current = true;
    cleanup(() => (current = false));
    const bots = await botRequest<Bot[]>(key).catch(() => []);
    if (!current || !Array.isArray(bots)) return;
    for (const bot of bots) {
      const runs = bot.history ?? [];
      runs.forEach((run, index) => {
        for (const trade of run.trades ?? []) {
          if (trade.close_id) continue;
          const origin = bot.name + ' · Run ' + (runs.length - index);
          if (pendingOrders.value) {
            if (trade.order_id && trade.resting?.action === 'submit') {
              const status =
                trade.status === 'partial' ? 'partially filled' : trade.status;
              origins.value.set(trade.order_id, {
                name: origin,
                manager: run.ended_ms === null ? bot.name : 'Manual',
                kind: trade.resting.kind?.toLowerCase(),
                status,
              });
            }
            continue;
          }
          for (const fill of trade.fills) {
            const managed = bot.managed_positions?.includes(fill.position_id);
            origins.value.set(fill.position_id, {
              name: origin,
              manager: managed ? 'Managed' : 'Unmanaged',
            });
          }
        }
      });
    }
  },
);
function amount(value: string | null) {
  if (!value) return '—';
  const [whole, fraction] = value.split('.');
  const grouped = whole.replace(/\B(?=(\d{3})+(?!\d))/g, ',');
  return fraction ? grouped + '.' + fraction : grouped;
}
function menuOption(label: string, icon: Component) {
  return { key: label, label, icon: () => h(NIcon, { component: icon }) };
}
const menu = [
  menuOption('Positions', BriefcaseOutline),
  menuOption('Pending orders', TimeOutline),
  menuOption('Deals', SwapHorizontalOutline),
  menuOption('Bot', HardwareChipOutline),
  menuOption('Trades', BarChartOutline),
];
function menuNode(option: MenuOption) {
  return {
    tabindex: 0,
    'data-section': String(option.key),
    'aria-expanded':
      expanded.value && section.value === option.key ? 'true' : 'false',
  } as const;
}
function menuKey(event: KeyboardEvent) {
  const item = (event.target as HTMLElement).closest<HTMLElement>(
    '[data-section]',
  );
  if (!item?.dataset.section) return;
  if (event.key === 'Enter' || event.key === ' ') {
    event.preventDefault();
    toggle(item.dataset.section);
  } else if (event.key === 'ArrowRight' || event.key === 'ArrowLeft') {
    event.preventDefault();
    const items = Array.from(
      (event.currentTarget as HTMLElement).querySelectorAll<HTMLElement>(
        '[data-section]',
      ),
    );
    items[
      (items.indexOf(item) +
        (event.key === 'ArrowRight' ? 1 : -1) +
        items.length) %
        items.length
    ].focus();
  }
}
function open(name: string) {
  section.value = name;
  expanded.value = true;
  log.isOpen = name === 'Trades' && !!log.selectedRun;
}
function toggle(name: string) {
  if (expanded.value && section.value === name) close();
  else open(name);
}
function close() {
  expanded.value = false;
  log.isOpen = false;
}
watch(
  () => log.consumesSpace,
  (visible) => {
    if (visible) {
      section.value = 'Trades';
      expanded.value = true;
    } else if (section.value === 'Trades') expanded.value = false;
  },
  { flush: 'sync' },
);
if (log.consumesSpace) open('Trades');
</script>
<template>
  <section
    class="account-drawer"
    aria-label="Workspace drawer"
    @keydown.esc="close"
  >
    <header class="drawer-rail">
      <n-menu
        mode="horizontal"
        class="drawer-menu"
        aria-label="Drawer sections"
        :options="menu"
        :icon-size="16"
        :value="expanded ? section : null"
        :node-props="menuNode"
        @keydown="menuKey"
        @update:value="toggle"
      />
      <div class="rail-account">
        <StatusTag v-bind="status" />
        <AccountPicker
          ref="picker"
          :account="account"
          :amount="amount"
          :stale="stale"
        />
        <n-button
          quaternary
          circle
          size="small"
          aria-label="Refresh account"
          :disabled="connection === 'Connecting'"
          @click="refresh"
          ><template #icon><n-icon :component="RefreshOutline" /></template
        ></n-button>
        <n-button
          quaternary
          circle
          size="small"
          :aria-label="expanded ? 'Collapse drawer' : 'Expand drawer'"
          :aria-expanded="expanded"
          @click="expanded ? close() : open(section)"
          ><template #icon
            ><n-icon
              :component="
                expanded ? ChevronDownOutline : ChevronUpOutline
              " /></template
        ></n-button>
      </div>
    </header>

    <BotPanel
      :visible="botTab"
      :revision="botRevision"
      :activity="account"
      :permission="
        viewedAccount?.can_trade === false
          ? 'Monitoring only'
          : account?.permission
      "
      :connection="connection"
      :viewed="viewed ?? undefined"
      @account="botAccount = $event"
      @saved="open('Bot')"
    />
    <template v-if="expanded && section !== 'Trades'">
      <div
        v-if="!botTab"
        class="drawer-scroll"
      >
        <n-empty
          v-if="!account"
          class="drawer-empty"
          :description="status.detail"
        />
        <template v-else>
          <small
            v-if="section === 'Deals'"
            class="deal-window"
            >Last 7 days{{
              account.moreDeals ? ' · More deals available at the broker' : ''
            }}</small
          >
          <n-empty
            v-if="!rows.length"
            class="drawer-empty"
            :description="'No ' + section.toLowerCase()"
          />
          <div
            v-else
            class="activity-scroll"
            ><n-table
              :bordered="false"
              :single-line="true"
              size="small"
            >
              <thead
                ><tr
                  ><th>Instrument</th
                  ><th>{{ pendingOrders ? 'Order type' : 'Side' }}</th
                  ><th>Units</th><th>Price</th
                  ><template v-if="section === 'Positions'"
                    ><th>Stop-loss</th><th>Take-profit</th></template
                  ><th>{{ pendingOrders ? 'Origin' : 'Time' }}</th
                  ><th>{{ pendingOrders ? 'Managed by' : 'ID' }}</th
                  ><th
                    v-if="section !== 'Deals'"
                    class="action-cell"
                    aria-label="Row action"
                  ></th></tr
              ></thead>
              <tbody
                ><tr
                  v-for="row in rows"
                  :key="row.id"
                  ><td
                    >{{ row.symbol
                    }}<small>{{
                      pendingOrders ? 'O-' + row.id : row.instrumentId
                    }}</small>
                    <small v-if="!pendingOrders && origins.has(row.id)"
                      >{{ origins.get(row.id)?.name }} ·
                      {{ origins.get(row.id)?.manager }}</small
                    ></td
                  >
                  <td v-if="pendingOrders"
                    >{{ row.side === 'BUY' ? 'Buy' : 'Sell' }}
                    {{ origins.get(row.id)?.kind }}
                    <small>{{ origins.get(row.id)?.status }}</small></td
                  >
                  <td v-else>{{ row.side }}</td>
                  <td>{{ row.quantity }}</td>
                  <td>{{ row.price ?? '—' }}</td>
                  <template v-if="section === 'Positions'">
                    <td>{{ row.stopLoss ?? '—' }}</td>
                    <td>{{ row.takeProfit ?? '—' }}</td>
                  </template>
                  <td>{{
                    pendingOrders
                      ? (origins.get(row.id)?.name ?? 'Unattributed')
                      : utc(row.time)
                  }}</td>
                  <td>{{
                    pendingOrders
                      ? (origins.get(row.id)?.manager ?? '—')
                      : row.id
                  }}</td>
                  <td
                    v-if="section !== 'Deals'"
                    class="action-cell"
                  >
                    <RowAction
                      :row="row"
                      :order-kind="
                        pendingOrders ? origins.get(row.id)?.kind : undefined
                      "
                      :account="account"
                      :action="action"
                      :disabled="
                        !canActOnRows ||
                        outcomes.some(
                          (item) =>
                            item.targetId === row.id && unresolved(item),
                        )
                      "
                      @submit="submit"
                    /> </td></tr
              ></tbody> </n-table
          ></div>
          <div
            v-if="section !== 'Deals' && outcomes.length"
            class="command-results"
            role="status"
          >
            <div
              v-for="item in outcomes"
              :key="item.commandId"
            >
              {{ item.symbol }} · {{ item.targetId }} ·
              {{ item.action === 'close' ? 'Close' : 'Cancel' }}
              {{ item.quantity ?? item.remaining }}
              <b>{{ labels[item.status] }}</b
              >{{ item.reason ? ' · ' + item.reason : '' }}
              <n-button
                v-if="unresolved(item)"
                size="tiny"
                quaternary
                @click="check(item)"
                >Check outcome</n-button
              >
            </div>
          </div>
        </template>
      </div>
      <footer
        v-if="account && !otherAccount"
        class="account-totals"
        aria-label="Account valuation"
      >
        <dl>
          <div
            v-for="(value, label) in {
              Balance: account.balance,
              Equity: account.equity,
              'Unrealized P&L': account.unrealized,
              'Used margin': account.usedMargin,
              'Free margin': account.freeMargin,
            }"
            :key="label"
          >
            <dt>{{ label }}</dt
            ><dd
              :class="
                label === 'Unrealized P&L' && value
                  ? value.startsWith('-')
                    ? 'loss'
                    : 'gain'
                  : ''
              "
              >{{ amount(value) }}</dd
            ></div
          >
        </dl>
        <div
          ><small
            >{{ connection }} · {{ account.mode }} ·
            {{ account.permission }}</small
          >
          <small :title="utc(account.time)"
            >{{ account.currency }} · {{ stale ? 'Stale' : 'Estimated' }}
            {{ utc(account.time).slice(11, 19) }} UTC</small
          ></div
        >
      </footer>
    </template>
    <div
      class="trades-section"
      v-if="section === 'Trades' || log.selectedRun"
      v-show="expanded && section === 'Trades'"
    >
      <BacktestHistory :visible="expanded && section === 'Trades'"
        ><slot
      /></BacktestHistory>
    </div>
  </section>
</template>
