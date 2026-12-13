<script setup lang="ts">
import { computed, ref, watch, onMounted, onUnmounted } from 'vue';
import { NButton, NInput, NEmpty, NFormItem } from 'naive-ui';
import BaseDataTable from '@/components/Common/BaseDataTable.vue';
import BaseStepModal from '@/components/Common/BaseStepModal.vue';
import BaseSelect from '@/components/Common/BaseSelect.vue';
import { useModalStore } from '@/stores/modalStore';
import { demoNotice, modeRestriction, recordingNotice } from './botRisk';
import { reviewAfterRefresh } from './stopEntries';
import StopReview from './StopReview.vue';
import StatusTag from '../StatusTag.vue';
import ExecutionHistory from './ExecutionHistory.vue';
import BotFlow from './BotFlow.vue';
import BotConfigurationSummary from './BotConfigurationSummary.vue';
import {
  accountKey,
  identity,
  botRequest,
  botWarnings,
  type Account,
  type Bot,
  type BotExecution,
  type Catalog,
} from './botConfiguration';
const props = defineProps<{
  visible: boolean;
  viewed?: string;
  revision: number;
  activity?: import('../useAccount').Account | null;
  permission?: string;
  connection: string;
}>();
const emit = defineEmits<{ saved: []; account: [Account | undefined] }>();
const modals = useModalStore();
const creating = computed(() => modals.isModalOpen('createBot'));
const catalog = ref<Catalog>();
const selected = ref('');
const account = computed(() =>
  catalog.value?.accounts.find((a) => accountKey(a) === selected.value),
);
const bots = ref<Bot[]>([]);
const latest = ref<{ key: string; bot: Bot }>();
const panel = ref<HTMLElement>();
const inspected = ref<Bot>();
const original = ref<Bot>();
const editing = ref<Bot>();
const newName = ref('');
const error = ref('');
const loading = ref(false);
const renaming = ref(false);
const action = ref<'configuration' | 'start' | 'stop'>('configuration');
const busy = ref(new Set<number>());
const pending = computed(() => busy.value.has(inspected.value?.id ?? 0));
const cancelEntries = ref(true);
const notice = ref('');
const confirmation = ref('');
const reload = ref(0);
function running(bot: Bot) {
  return bot.history?.[0]?.ended_ms === null;
}
function restriction(bot: Bot) {
  if (running(bot)) return '';
  if (bot.start_restriction) return bot.start_restriction;
  if (
    !catalog.value?.strategies.some(
      (s) =>
        s.strategy_id === bot.configuration.strategy_id &&
        s.strategy_version === bot.configuration.strategy_version,
    )
  )
    return 'Revision unavailable. Copy the configuration to choose the current revision.';
  if (props.connection !== 'Connected') return props.connection;
  if (selected.value !== props.viewed) return 'Account not connected';
  if (props.permission !== 'Trading')
    return props.permission || 'Trading permission unavailable';
  const reason = modeRestriction(bot, account.value?.mode, props.activity);
  if (reason) return reason;
  if (['W1', 'MN1'].includes(bot.configuration.timeframe))
    return 'Recording supports strategies on intraday and daily bars.';
  if (
    bots.value.some(
      (other) => other.instrument_id === bot.instrument_id && running(other),
    )
  )
    return 'Another Bot is running on this instrument.';
  return '';
}
function inspect(bot: Bot, next: typeof action.value) {
  notice.value = '';
  cancelEntries.value = true;
  action.value = next;
  inspected.value = bot;
  confirmation.value = crypto.randomUUID();
}
async function confirm() {
  const bot = inspected.value;
  if (!bot || pending.value || restriction(bot)) return;
  const stopping = running(bot);
  const key = selected.value;
  busy.value.add(bot.id);
  try {
    const result = await botRequest<BotExecution>(
      key + '/' + bot.id + (stopping ? '/stop' : '/start'),
      stopping
        ? {
            execution_id: bot.history![0].execution_id,
            retain_entries: !cancelEntries.value,
          }
        : { request_id: confirmation.value, demo_orders: bot.demo_orders },
    );
    if (key !== selected.value) return;
    bot.history = [
      stopping ? { ...bot.history![0], ...result } : result,
      ...(bot.history ?? []).filter(
        (r) => r.execution_id !== result.execution_id,
      ),
    ];
    if (inspected.value === bot) {
      if (stopping) {
        action.value = 'configuration';
        notice.value = 'Execution ' + bot.history.length + ' stopped.';
        confirmation.value = crypto.randomUUID();
      } else inspected.value = undefined;
    }
  } catch (e) {
    if (inspected.value === bot) notice.value = (e as Error).message;
  } finally {
    busy.value.delete(bot.id);
    if (key === selected.value) reload.value++;
  }
}
watch(selected, () => {
  inspected.value = undefined;
});
watch(account, (a) => emit('account', a));
const catalogRevision = ref(0);
function refreshCatalog() {
  catalogRevision.value++;
}
onMounted(() => window.addEventListener('strategies-reloaded', refreshCatalog));
onUnmounted(() =>
  window.removeEventListener('strategies-reloaded', refreshCatalog),
);
const openingDraft = ref(false);
watch(
  [() => props.visible, creating, catalogRevision, () => props.connection],
  async ([visible, draft], previous, cleanup) => {
    if (!draft) openingDraft.value = false;
    else if (!previous[1]) openingDraft.value = true;
    if (!visible && !draft) return;
    let current = true;
    cleanup(() => (current = false));
    error.value = '';
    try {
      const result = await botRequest<Catalog>('catalog');
      if (!current) return;
      if (!result.accounts.length)
        throw new Error('No authorized Trading Account.');
      catalog.value = result;
      const preferred =
        result.accounts.find((a) => accountKey(a) === selected.value) ??
        result.accounts.find((a) => accountKey(a) === props.viewed) ??
        result.accounts[0];
      selected.value = accountKey(preferred);
    } catch (e) {
      if (current) {
        catalog.value = undefined;
        error.value = (e as Error).message;
      }
    } finally {
      if (current) openingDraft.value = false;
    }
  },
  { immediate: true },
);
watch(
  [() => props.visible, selected, latest, () => props.revision, reload],
  async ([visible, key, saved], previous, cleanup) => {
    if (!visible || !key) return;
    let current = true;
    cleanup(() => (current = false));
    if (!previous[0] || key !== previous[1] || saved !== previous[2]) {
      editing.value = undefined;
      bots.value =
        saved && saved !== previous[2] && saved.key === key ? [saved.bot] : [];
      if (panel.value) panel.value.scrollTop = 0;
    }
    error.value = '';
    loading.value = true;
    try {
      const result = await botRequest<Bot[]>(key);
      if (current) {
        bots.value = result.reverse();
        if (editing.value)
          editing.value = bots.value.find((b) => b.id === editing.value?.id);
        if (inspected.value && !pending.value && action.value !== 'start') {
          const updated = bots.value.find((b) => b.id === inspected.value?.id);
          inspected.value =
            action.value === 'configuration'
              ? updated
              : reviewAfterRefresh(inspected.value, updated);
        }
      }
    } catch (e) {
      if (current) error.value = (e as Error).message;
    } finally {
      if (current) loading.value = false;
    }
  },
);
function close() {
  original.value = undefined;
  modals.closeModal();
}
function saved(a: Account, bot: Bot) {
  selected.value = accountKey(a);
  latest.value = { key: selected.value, bot };
  close();
  emit('saved');
}
function copy() {
  original.value = inspected.value;
  inspected.value = undefined;
  modals.openModal('createBot');
}
async function rename() {
  if (!editing.value || renaming.value) return;
  const bot = editing.value;
  renaming.value = true;
  try {
    const result = await botRequest<Bot>(
      selected.value + '/' + bot.id,
      { name: newName.value.trim() },
      'PATCH',
    );
    bot.name = result.name;
    editing.value = undefined;
  } catch (e) {
    error.value = (e as Error).message;
  } finally {
    renaming.value = false;
  }
}
</script>
<template>
  <div
    v-if="visible"
    ref="panel"
    class="drawer-scroll"
  >
    <n-form-item
      v-if="catalog && account"
      label="Trading Account"
      label-placement="left"
      :show-feedback="false"
    >
      <BaseSelect
        v-if="catalog.accounts.length > 1"
        v-model:value="selected"
        :disabled="!!editing"
        :options="
          catalog.accounts.map((a) => ({
            value: accountKey(a),
            label: identity(a),
          }))
        "
        :input-props="{ 'aria-label': 'Trading Account' }"
      />
      <span v-else>{{ identity(account) }}</span>
    </n-form-item>
    <p
      v-if="error"
      role="alert"
      >{{ error }}</p
    >
    <n-empty
      v-else-if="!bots.length"
      class="drawer-empty"
      :description="loading || !account ? 'Loading Bots…' : 'No Bots'"
    />
    <BaseDataTable
      v-if="account && bots.length"
      class="bot-table"
      size="small"
    >
      <thead
        ><tr
          ><th>Bot</th><th>Instrument</th><th>Timeframe</th><th>Status</th
          ><th class="bot-action-cell">Actions</th></tr
        ></thead
      >
      <tbody
        ><tr
          v-for="bot in bots"
          :key="bot.id"
        >
          <td class="bot-name"
            ><n-input
              v-if="editing === bot"
              v-model:value="newName"
              :maxlength="128"
              :input-props="{ 'aria-label': 'Bot name' }"
            /><b v-else
              >{{ bot.name }}
              <n-button
                text
                size="tiny"
                :disabled="!!editing"
                @click="
                  editing = bot;
                  newName = bot.name;
                "
                >Rename</n-button
              ></b
            ><small>{{ bot.configuration.display_name }}</small></td
          >
          <td class="bot-instrument">{{ bot.configuration.symbol }}</td
          ><td class="bot-timeframe">{{ bot.configuration.timeframe }}</td>
          <td class="bot-status">
            <div class="bot-states">
              <StatusTag
                :label="running(bot) ? 'Running' : 'Stopped'"
                :tone="running(bot) ? 'success' : 'default'"
                :detail="identity(account)"
              />
              <StatusTag
                v-for="warning in botWarnings(bot, restriction(bot))"
                :key="warning.label"
                :label="warning.label"
                :detail="warning.detail"
                tone="warning"
              /> </div
          ></td>
          <td class="bot-action-cell"
            ><div class="bot-actions">
              <template v-if="editing === bot">
                <n-button
                  size="small"
                  :disabled="renaming"
                  @click="editing = undefined"
                  >Cancel</n-button
                >
                <n-button
                  size="small"
                  :disabled="!newName.trim()"
                  :loading="renaming"
                  @click="rename"
                  >Save name</n-button
                >
              </template>
              <template v-else>
                <n-button
                  size="small"
                  :disabled="!!editing"
                  @click="inspect(bot, 'configuration')"
                  >View configuration</n-button
                >
                <n-button
                  size="small"
                  :disabled="
                    !!editing || !!restriction(bot) || busy.has(bot.id)
                  "
                  @click="inspect(bot, running(bot) ? 'stop' : 'start')"
                  >{{ running(bot) ? 'Stop Bot' : 'Start Bot' }}</n-button
                >
              </template>
            </div></td
          >
        </tr></tbody
      >
    </BaseDataTable>
  </div>
  <template v-if="creating">
    <BotFlow
      v-if="catalog && account && !openingDraft"
      :account="account"
      :catalog="catalog"
      :original="original"
      @close="close"
      @saved="saved"
    />
    <BaseStepModal
      v-else
      :show="true"
      title="Create Bot"
      class="bot-setup"
      @update:show="close"
      >{{ error || 'Loading Trading Accounts…' }}</BaseStepModal
    >
  </template>
  <BaseStepModal
    v-else-if="inspected && account"
    class="bot-inspection"
    :show="true"
    :title="
      action === 'start'
        ? 'Confirm Start'
        : action === 'stop'
          ? 'Stop Bot'
          : 'Bot configuration'
    "
    @update:show="inspected = undefined"
  >
    <p
      v-if="action === 'stop'"
      class="bot-source"
      >{{ identity(account) }} · {{ inspected.name }} ·
      {{ inspected.configuration.symbol }} · Running</p
    >
    <main class="flow-body">
      <p
        v-if="notice"
        role="status"
        class="flow-feedback"
        >{{ notice }}</p
      >
      <StopReview
        v-if="action === 'stop'"
        v-model="cancelEntries"
        :bot="inspected"
        :pending="pending"
      />
      <template v-else>
        <ExecutionHistory
          v-if="action === 'configuration' && inspected.history?.length"
          :runs="inspected.history"
        />
        <p
          v-if="
            !running(inspected) &&
            inspected.demo_orders &&
            !restriction(inspected)
          "
          class="flow-hint"
        >
          {{ demoNotice(inspected.configuration, account.mode) }}
        </p>
        <BotConfigurationSummary
          :account="account"
          :bot="inspected"
          :strategy="
            catalog?.strategies.find(
              (s) =>
                s.strategy_id === inspected?.configuration.strategy_id &&
                s.strategy_version === inspected.configuration.strategy_version,
            )
          "
        />
        <p
          v-if="restriction(inspected) && !inspected.start_restriction"
          class="flow-hint"
          ><b>Start unavailable</b> · {{ restriction(inspected) }}</p
        >
        <p
          v-else-if="!running(inspected) && !inspected.demo_orders"
          class="bot-source"
          >{{ recordingNotice(inspected.configuration.execution) }}</p
        >
      </template>
    </main>
    <template #footer>
      <div class="flow-foot">
        <template v-if="action === 'stop'">
          <n-button
            :disabled="pending"
            @click="action = 'configuration'"
            >Back to configuration</n-button
          >
          <n-button
            type="primary"
            :loading="pending"
            @click="confirm"
            >Confirm Stop</n-button
          >
        </template>
        <template v-else>
          <n-button
            :disabled="pending"
            @click="copy"
            >Copy configuration</n-button
          >
          <n-button
            v-if="running(inspected)"
            type="primary"
            @click="inspect(inspected, 'stop')"
            >Stop Bot</n-button
          >
          <n-button
            v-else
            type="primary"
            :disabled="!!restriction(inspected)"
            :loading="pending"
            @click="confirm"
            >Confirm Start</n-button
          >
        </template>
      </div>
    </template>
  </BaseStepModal>
</template>
