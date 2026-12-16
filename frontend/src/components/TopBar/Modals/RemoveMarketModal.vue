<template>
  <BaseModal
    ref="baseModal"
    modal-id="removeMarket"
    title="Remove market data"
    :close-disabled="pending !== null"
  >
    <div class="content">
      <div class="identity">
        <strong>{{ market.symbol }}</strong>
        <span>{{ market.market_type }} · {{ market.exchange }}</span>
      </div>
      <p>Choose what to delete. Both actions are permanent.</p>
      <section class="choice">
        <h3>Candles only</h3>
        <p id="candles-scope"
          >Delete the stored candle history and keep the market and its
          settings.
          <template v-if="market.source_type === 'broker'"
            >Broker collection can add candles again.</template
          >
        </p>
        <n-button
          secondary
          type="error"
          aria-describedby="candles-scope"
          :loading="pending === 'candles'"
          :disabled="pending !== null"
          class="button-remove"
          @click="remove('candles')"
          >{{
            pending === 'candles' ? 'Deleting candles…' : 'Delete candles'
          }}</n-button
        >
      </section>
      <section class="choice">
        <h3>Entire market</h3>
        <p id="market-scope"
          >Delete the market from your market list along with its settings and
          stored candle history.
          <template v-if="market.source_type === 'broker'"
            >This also stops collection and deletes the market’s download
            history.</template
          >
        </p>
        <n-button
          type="error"
          aria-describedby="market-scope"
          :loading="pending === 'market'"
          :disabled="pending !== null"
          class="button-remove"
          @click="remove('market')"
          >{{
            pending === 'market'
              ? 'Deleting market…'
              : 'Delete market and candles'
          }}</n-button
        >
      </section>
      <p
        v-if="error"
        role="alert"
        >{{ error }}</p
      >
    </div>
    <template #footer>
      <n-button
        :disabled="pending !== null"
        @click="baseModal?.close()"
        >Cancel</n-button
      >
    </template>
  </BaseModal>
</template>

<script setup lang="ts">
import { ref } from 'vue';
import { NButton } from 'naive-ui';
import { deleteCandles } from '@/api/candleClient';
import { deleteMarket } from '@/api/marketClient';
import BaseModal from '@/components/Common/BaseModal.vue';
import { useMarketsStore } from '@/stores/marketsStore';
import type { Market } from '@/types/contracts';

type Removal = 'candles' | 'market';

const props = defineProps<{ market: Market }>();
const emit = defineEmits<{
  (event: 'market-removed', market: Market): void;
}>();
const marketsStore = useMarketsStore();
const baseModal = ref<{ close: () => void } | null>(null);
const pending = ref<Removal | null>(null);
const error = ref('');

async function remove(action: Removal): Promise<void> {
  if (pending.value) return;
  pending.value = action;
  error.value = '';
  const market = props.market;
  const { symbol, exchange, symbol_id: marketId } = market;
  try {
    if (action === 'candles') {
      await deleteCandles(symbol, { exchange, marketId });
      if (
        market.source_type !== 'broker' ||
        marketsStore.visible.some((item) => item.symbol_id === marketId)
      )
        emit('market-removed', market);
    } else {
      await deleteMarket(symbol, { exchange, marketId });
      await marketsStore.fetch();
    }
    baseModal.value?.close();
  } catch (cause) {
    error.value =
      cause instanceof Error
        ? cause.message
        : 'Deletion failed. Please try again.';
  } finally {
    pending.value = null;
  }
}
</script>

<style scoped>
.content {
  display: grid;
  gap: var(--design-space-md);
  padding: var(--design-space-lg);
}
.identity {
  display: flex;
  align-items: baseline;
  flex-wrap: wrap;
  gap: var(--design-space-sm);
}
.identity strong {
  font-size: var(--design-text-heading);
}
.identity span,
.choice p {
  color: var(--design-color-muted);
}
p,
h3 {
  margin: 0;
}
h3 {
  font-size: var(--design-text-body);
}
.choice {
  display: grid;
  justify-items: start;
  gap: var(--design-space-sm);
  padding: var(--design-space-md);
  border: 1px solid var(--design-color-border);
  border-radius: var(--design-radius-panel);
}
[role='alert'] {
  color: var(--design-color-error);
}
</style>
