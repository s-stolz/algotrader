<script setup lang="ts">
import { computed, reactive, ref, watch } from 'vue';
import { useRoute } from 'vue-router';
import { NButton, NButtonGroup, NIcon, NSplit } from 'naive-ui';
import ChevronDownOutline from '@vicons/ionicons5/es/ChevronDownOutline';
import ChevronUpOutline from '@vicons/ionicons5/es/ChevronUpOutline';
import { useExecutionLogStore } from '@/stores/executionLogStore';
import { sampleAccount, format } from './accounts';
import AccountPicker from './AccountPicker.vue';
import DrawerContent from './DrawerContent.vue';
import './prototype.css';

defineOptions({ inheritAttrs: false });
const route = useRoute();
const log = useExecutionLogStore();
const accounts = reactive([sampleAccount(false), sampleAccount(true)]);
const index = ref(0);
const account = computed(() => accounts[index.value]);
const outcome = ref('Confirm');
const sections = ['Positions', 'Pending orders', 'Deals', 'Bot', 'Trades'];
const section = ref(
  sections.includes(String(route.query.drawer))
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
      <template #1><slot name="1" /></template>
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
            <n-button-group
              class="drawer-tabs"
              size="small"
              role="tablist"
              aria-label="Drawer sections"
            >
              <n-button
                v-for="name in sections"
                :key="name"
                role="tab"
                :aria-selected="expanded && section === name"
                :secondary="expanded && section === name"
                :quaternary="!expanded || section !== name"
                :type="expanded && section === name ? 'primary' : 'default'"
                @click="toggle(name)"
                >{{ name }}</n-button
              >
            </n-button-group>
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
  </div>
</template>
