<script setup lang="ts">
// Three bottom drawer interactions share the mounted workspace and its trade log.
import {
  computed,
  onMounted,
  onBeforeUnmount,
  reactive,
  ref,
  watch,
} from 'vue';
import { useRoute, useRouter } from 'vue-router';
import { NSplit } from 'naive-ui';
import { useExecutionLogStore } from '@/stores/executionLogStore';
import { sampleAccount, format } from './accounts';
import { drawerVariants, isDrawerVariant } from './variants';
import DrawerContent from './DrawerContent.vue';
import './prototype.css';

defineOptions({ inheritAttrs: false });
const route = useRoute();
const router = useRouter();
const log = useExecutionLogStore();
const variant = computed(() =>
  isDrawerVariant(route.query.variant) ? route.query.variant : 'A',
);
const accounts = reactive([sampleAccount(false), sampleAccount(true)]);
const index = ref(0);
const account = computed(() => accounts[index.value]);
const outcome = ref('Confirm');
const tools = ref(false);
const sections = ['Positions', 'Pending orders', 'Deals', 'Bot', 'Trades'];
const section = ref(
  sections.includes(String(route.query.drawer))
    ? String(route.query.drawer)
    : 'Positions',
);
const expanded = ref(route.query.drawer === section.value || log.consumesSpace);
const docked = computed(() => expanded.value && variant.value !== 'C');
const ratio = ref(0.66);
const equity = computed(
  () =>
    account.value.balance +
    account.value.positions.reduce((sum, row) => sum + row.pnl, 0),
);
const accountState = computed(() =>
  account.value.connection === 'Checking ownership'
    ? 'Ready'
    : account.value.connection,
);
const sectionLabel = (name: string) => {
  if (name === 'Positions') return name + ' ' + account.value.positions.length;
  if (name === 'Pending orders')
    return name + ' ' + account.value.orders.length;
  return name;
};
function open(name: string) {
  section.value = name;
  expanded.value = true;
  log.isOpen = name === 'Trades' && !!log.selectedRun;
}
function close() {
  expanded.value = false;
  log.isOpen = false;
}
function toggle(name: string) {
  if (expanded.value && section.value === name) close();
  else open(name);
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
function cycle(step: number) {
  const keys = Object.keys(drawerVariants);
  const next =
    keys[(keys.indexOf(variant.value) + step + keys.length) % keys.length];
  void router.replace({ query: { ...route.query, variant: next } });
}
function keydown(event: KeyboardEvent) {
  if (
    event.defaultPrevented ||
    (event.target as HTMLElement).closest(
      'input,textarea,select,[contenteditable=true]',
    )
  )
    return;
  if (event.key === 'Escape' && tools.value) tools.value = false;
  else if (event.key === 'Escape' && expanded.value) close();
  else if (event.altKey && ['ArrowLeft', 'ArrowRight'].includes(event.key)) {
    event.preventDefault();
    cycle(event.key === 'ArrowLeft' ? -1 : 1);
  }
}
function resize(value: number | string) {
  ratio.value = Math.max(0.45, Math.min(0.85, Number(value)));
}
onMounted(() => window.addEventListener('keydown', keydown));
onBeforeUnmount(() => window.removeEventListener('keydown', keydown));
</script>
<template>
  <div
    class="drawer-prototype"
    :class="'variant-' + variant"
  >
    <div class="split-region">
      <n-split
        direction="vertical"
        :size="docked ? ratio : 1"
        :min="docked ? 0.45 : 1"
        :max="docked ? 0.85 : 1"
        :disabled="!docked"
        :resize-trigger-size="docked ? 8 : 0"
        @update:size="resize"
      >
        <template #1><slot name="1" /></template>
        <template #resize-trigger
          ><div
            v-if="docked"
            class="trade-split-grip drawer-grip"
            role="separator"
            aria-label="Resize chart and drawer"
            aria-orientation="horizontal"
            tabindex="0"
            :aria-valuemin="45"
            :aria-valuemax="85"
            :aria-valuenow="Math.round(ratio * 100)"
            @keydown.up.prevent="resize(ratio - 0.05)"
            @keydown.down.prevent="resize(ratio + 0.05)"
            ><span /></div
        ></template>
        <template #2
          ><div
            id="docked-account-drawer"
            class="drawer-target"
        /></template>
      </n-split>
      <div
        v-if="variant === 'C'"
        id="overlay-account-drawer"
        class="overlay-target"
        :hidden="!expanded"
      />
    </div>
    <Teleport
      defer
      :to="
        variant === 'C' ? '#overlay-account-drawer' : '#docked-account-drawer'
      "
    >
      <DrawerContent
        v-if="expanded"
        v-model:index="index"
        :accounts="accounts"
        :section="section"
        :sections="sections"
        :variant="variant"
        :outcome="outcome"
        @select="open"
        @close="close"
      >
        <template #trades><slot name="2" /></template>
      </DrawerContent>
    </Teleport>
    <footer class="terminal-footer">
      <nav
        v-if="variant === 'A'"
        aria-label="Drawer sections"
        class="footer-tabs"
      >
        <button
          v-for="name in sections"
          :key="name"
          :aria-expanded="expanded && section === name"
          @click="toggle(name)"
          >{{ sectionLabel(name) }}</button
        >
      </nav>
      <div
        v-else-if="variant === 'B'"
        class="status-strip"
      >
        <button
          class="strip-account"
          :aria-expanded="expanded"
          @click="expanded ? close() : open(section)"
          ><span class="chevron">{{ expanded ? '⌄' : '⌃' }}</span
          >{{ account.identity }}</button
        >
        <span>{{ accountState }}</span
        ><span
          >Equity <b>${{ format(equity) }}</b></span
        >
        <button @click="toggle('Positions')"
          >{{ account.positions.length }} positions</button
        >
        <button @click="toggle('Bot')"
          >Bot · {{ account.running ? 'Running' : 'Stopped' }}</button
        >
      </div>
      <button
        v-else
        class="handle"
        :aria-expanded="expanded"
        @click="expanded ? close() : open(section)"
        ><i />{{ expanded ? 'Hide drawer' : 'Workspace tools' }}</button
      >
      <div class="preview-switch">
        <button
          aria-label="Previous variant"
          @click="cycle(-1)"
          >‹</button
        >
        <button
          aria-label="Prototype settings"
          :aria-expanded="tools"
          @click="tools = !tools"
          >Preview {{ variant }}</button
        >
        <button
          aria-label="Next variant"
          @click="cycle(1)"
          >›</button
        >
      </div>
      <div
        v-if="tools"
        class="simulation-menu"
      >
        <strong>{{ variant }} · {{ drawerVariants[variant] }}</strong>
        <label
          >Simulated account state
          <select v-model="account.connection"
            ><option
              v-for="state in [
                'Ready',
                'Disconnected',
                'Checking ownership',
                'Monitoring only',
              ]"
              :key="state"
              >{{ state }}</option
            ></select
          ></label
        >
        <label
          >Simulated broker response
          <select v-model="outcome"
            ><option>Confirm</option
            ><option>Reject</option
            ><option>Unknown</option
            ><option>Mixed</option></select
          ></label
        >
        <button
          @click="
            accounts[index] = sampleAccount(index === 1);
            outcome = 'Confirm';
          "
          >Reset simulated account</button
        >
      </div>
    </footer>
  </div>
</template>
