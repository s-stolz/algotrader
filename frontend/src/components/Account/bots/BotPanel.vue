<script setup lang="ts">
import { computed, ref, watch } from 'vue';
import { NButton, NInput, NEmpty } from 'naive-ui';
import BaseDataTable from '@/components/Common/BaseDataTable.vue';
import BaseStepModal from '@/components/Common/BaseStepModal.vue';
import BaseSelect from '@/components/Common/BaseSelect.vue';
import { useModalStore } from '@/stores/modalStore';
import StatusTag from '../StatusTag.vue';
import BotFlow from './BotFlow.vue';
import BotConfigurationSummary from './BotConfigurationSummary.vue';
import {
  accountKey,
  identity,
  botRequest,
  type Account,
  type Bot,
  type Catalog,
} from './botConfiguration';
const props = defineProps<{ visible: boolean; viewed?: string }>();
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
watch(account, (a) => emit('account', a));
watch(
  [() => props.visible, creating],
  async ([visible, draft], _, cleanup) => {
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
    }
  },
  { immediate: true },
);
watch(
  [() => props.visible, selected, latest],
  async ([visible, key, saved], previous, cleanup) => {
    editing.value = undefined;
    if (!visible || !key) return;
    let current = true;
    cleanup(() => (current = false));
    bots.value =
      saved && saved !== previous[2] && saved.key === key ? [saved.bot] : [];
    if (panel.value) panel.value.scrollTop = 0;
    error.value = '';
    loading.value = true;
    try {
      const result = await botRequest<Bot[]>(key);
      if (current) bots.value = result.reverse();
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
    <BaseSelect
      v-if="catalog && catalog.accounts.length > 1"
      v-model:value="selected"
      :disabled="!!editing"
      :options="
        catalog.accounts.map((a) => ({
          value: accountKey(a),
          label: identity(a),
        }))
      "
      :input-props="{ 'aria-label': 'Bot account' }"
    />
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
            /><b v-else>{{ bot.name }}</b
            ><small>{{ bot.configuration.display_name }}</small></td
          >
          <td class="bot-instrument">{{ bot.configuration.symbol }}</td
          ><td class="bot-timeframe">{{ bot.configuration.timeframe }}</td>
          <td class="bot-status"
            ><StatusTag
              label="Stopped"
              tone="default"
              :detail="identity(account)"
          /></td>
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
                  @click="inspected = bot"
                  >View configuration</n-button
                >
                <n-button
                  size="small"
                  :disabled="!!editing"
                  @click="
                    editing = bot;
                    newName = bot.name;
                  "
                  >Rename</n-button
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
      v-if="catalog && account"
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
    title="Bot configuration"
    @update:show="inspected = undefined"
  >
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
    <template #footer
      ><div class="flow-foot"
        ><n-button @click="copy">Copy configuration</n-button></div
      ></template
    >
  </BaseStepModal>
</template>
