<script setup lang="ts">
import {
  computed,
  h,
  provide,
  reactive,
  ref,
  watch,
  type Component,
} from 'vue';
import { useRoute } from 'vue-router';
import { NButton, NMenu, NIcon, NSplit } from 'naive-ui';
import type { MenuOption } from 'naive-ui';
import BriefcaseOutline from '@vicons/ionicons5/es/BriefcaseOutline';
import TimeOutline from '@vicons/ionicons5/es/TimeOutline';
import SwapHorizontalOutline from '@vicons/ionicons5/es/SwapHorizontalOutline';
import HardwareChipOutline from '@vicons/ionicons5/es/HardwareChipOutline';
import BarChartOutline from '@vicons/ionicons5/es/BarChartOutline';
import ChevronDownOutline from '@vicons/ionicons5/es/ChevronDownOutline';
import ChevronUpOutline from '@vicons/ionicons5/es/ChevronUpOutline';
import { useExecutionLogStore } from '@/stores/executionLogStore';
import { sampleAccount, format } from './accounts';
import AccountPicker from './AccountPicker.vue';
import DrawerContent from './DrawerContent.vue';
import './prototype.css';

defineOptions({ inheritAttrs: false });
import BotFlow from './bot-flow/BotFlow.vue';
import { botFlowKey } from './bot-flow/review';
const flow = ref<InstanceType<typeof BotFlow> | null>(null);
provide(botFlowKey, {
  inspect: (bot, screen) => flow.value?.inspect(bot, screen),
  fromRun: (run) => flow.value?.fromRun(run),
});
const route = useRoute();
const log = useExecutionLogStore();
const accounts = reactive([sampleAccount(false), sampleAccount(true)]);
const index = ref(0);
const account = computed(() => accounts[index.value]);
const outcome = ref('Confirm');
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
const section = ref(
  menu.some((item) => item.key === route.query.drawer)
    ? String(route.query.drawer)
    : 'Positions',
);
const expanded = ref(route.query.drawer === section.value || log.consumesSpace);
const ratio = ref(0.65);
const measures = computed(() => {
  const pnl = account.value.positions.reduce((sum, row) => sum + row.pnl, 0);
  const used = account.value.positions.reduce(
    (sum, row) => sum + row.units * 0.035,
    0,
  );
  const equity = account.value.balance + pnl;
  return {
    Balance: account.value.balance,
    Equity: equity,
    'Unrealized P&L': pnl,
    'Used margin': used,
    'Free margin': equity - used,
  };
});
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
    } else if (section.value === 'Trades' && log.selectedRun)
      expanded.value = false;
  },
  { flush: 'sync' },
);
if (
  log.consumesSpace ||
  (log.selectedRun && expanded.value && section.value === 'Trades')
)
  open('Trades');
function resize(value: number | string) {
  ratio.value = Math.max(0.4, Math.min(0.78, Number(value)));
}
</script>
<template>
  <div class="drawer-prototype">
    <n-split
      direction="vertical"
      :size="expanded ? ratio : 'calc(100% - var(--rail-height))'"
      :min="0.4"
      :max="0.78"
      :disabled="!expanded"
      :resize-trigger-size="expanded ? 5 : 0"
      @update:size="resize"
    >
      <template #1
        ><div class="flow-chart"
          ><slot name="1" /><n-button
            v-if="route.path === '/'"
            size="small"
            class="flow-create"
            @click="flow?.fromChart()"
            >Create Bot from chart</n-button
          ></div
        ></template
      >
      <template #resize-trigger
        ><div
          v-if="expanded"
          class="drawer-grip"
          role="separator"
          aria-label="Resize chart and drawer"
          aria-orientation="horizontal"
          tabindex="0"
          :aria-valuemin="40"
          :aria-valuemax="78"
          :aria-valuenow="Math.round(ratio * 100)"
          @keydown.up.prevent="resize(ratio - 0.05)"
          @keydown.down.prevent="resize(ratio + 0.05)"
          ><span /></div
      ></template>
      <template #2>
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
              <AccountPicker
                v-model:index="index"
                v-model:outcome="outcome"
                :accounts="accounts"
                :equity="measures.Equity"
                @reset="
                  accounts[index] = sampleAccount(index === 1);
                  outcome = 'Confirm';
                "
              />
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
          <template v-if="expanded">
            <DrawerContent
              :section="section"
              :account="account"
              :outcome="outcome"
              ><template #trades><slot name="2" /></template
            ></DrawerContent>
            <footer
              v-if="section !== 'Trades'"
              class="account-totals"
              aria-label="Account valuation"
            >
              <dl
                ><div
                  v-for="(value, label) in measures"
                  :key="label"
                  ><dt>{{ label }}</dt
                  ><dd
                    :class="
                      label === 'Unrealized P&L'
                        ? value >= 0
                          ? 'gain'
                          : 'loss'
                        : ''
                    "
                    >{{ format(value) }}</dd
                  ></div
                ></dl
              >
              <small
                >USD ·
                {{
                  account.connection === 'Disconnected' ? 'Stale' : 'Estimated'
                }}
                09:42:18 UTC</small
              >
            </footer>
          </template>
        </section>
      </template>
    </n-split>
    <BotFlow
      ref="flow"
      :accounts="accounts"
      :index="index"
      :outcome="outcome"
      @saved="
        index = $event;
        open('Bot');
      "
    />
  </div>
</template>
