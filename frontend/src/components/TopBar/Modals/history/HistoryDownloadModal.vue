<template>
  <BaseModal
    ref="modal"
    modal-id="historyDownload"
    :title="`Download history · ${market.symbol}`"
  >
    <div class="history-download">
      <BaseAsyncState
        v-if="loading"
        kind="loading"
        label="Loading stored history"
      />
      <template v-else>
        <div
          v-if="coverage"
          class="stored-count"
          ><span>Stored M1 candles</span
          ><strong>{{ coverage.candle_count.toLocaleString() }}</strong></div
        >
        <template v-if="requestVisible">
          <n-radio-group
            v-model:value="mode"
            aria-label="Download by"
          >
            <n-radio-button value="count">Candle count</n-radio-button>
            <n-radio-button value="date">Start date</n-radio-button>
          </n-radio-group>
          <label v-if="mode === 'count'"
            >Additional M1 candles
            <n-input-number
              v-model:value="candleCount"
              :min="1"
              :max="1000000"
              :precision="0"
              aria-label="Additional M1 candles"
            />
          </label>
          <label v-else
            >Back to date (UTC)
            <BaseDatePicker
              type="date"
              :formatted-value="startDate || null"
              value-format="yyyy-MM-dd"
              format="yyyy-MM-dd"
              :is-date-disabled="dateDisabled"
              aria-label="Back to date (UTC)"
              @update:formatted-value="startDate = $event ?? ''"
            />
          </label>
        </template>
        <section
          v-else-if="current"
          class="download-status"
          aria-label="Download status"
        >
          <strong role="status">{{ statusLabels[current.status] }}</strong>
          <n-progress
            type="line"
            :percentage="percentage"
            :status="progressStatus"
            :aria-label="
              current.candle_count
                ? 'Requested candles downloaded'
                : 'Date range checked'
            "
          />
          <span v-if="current.candle_count"
            >{{ current.inserted_count.toLocaleString() }} of
            {{ current.candle_count.toLocaleString() }} candles downloaded</span
          >
          <span v-else
            >{{ current.inserted_count.toLocaleString() }} candles downloaded ·
            Checked back to {{ timestamp(current.cursor_ms) }}</span
          >
          <span
            v-if="current.failure_reason"
            role="alert"
            >{{ current.failure_reason }}</span
          >
          <span v-if="current.availability_reason">{{
            current.availability_reason
          }}</span>
          <span v-if="active && !connected">Live progress is unavailable.</span>
        </section>
      </template>
      <div
        v-if="error"
        role="alert"
        >{{ error }}</div
      >
      <n-button
        v-if="error || (!connected && active)"
        size="small"
        @click="refresh"
        >Refresh status</n-button
      >
    </div>
    <template #footer>
      <div class="actions">
        <n-button
          v-if="requestVisible || active"
          @click="modal?.close()"
          >{{ offer && !current ? 'Skip' : 'Close' }}</n-button
        >
        <n-button
          v-if="requestVisible"
          type="primary"
          :loading="submitting"
          :disabled="
            loading ||
            !coverage ||
            (mode === 'date' ? !startDate : !candleCount)
          "
          @click="submit"
          >Download</n-button
        >
        <n-button
          v-else-if="active"
          :loading="submitting"
          :disabled="current?.cancel_requested"
          @click="change('cancel')"
          >{{
            current?.cancel_requested ? 'Cancelling…' : 'Cancel download'
          }}</n-button
        >
        <template v-else-if="current">
          <n-button
            v-if="current.status === 'failed' || current.status === 'cancelled'"
            :loading="submitting"
            @click="change('retry')"
            >Retry download</n-button
          >
          <n-button
            :disabled="submitting"
            @click="previousJob = current.id"
            >Download more</n-button
          >
          <n-button
            type="primary"
            @click="modal?.close()"
            >Done</n-button
          >
        </template>
      </div>
    </template>
  </BaseModal>
</template>

<script setup lang="ts">
import { computed, ref } from 'vue';
import {
  NButton,
  NInputNumber,
  NProgress,
  NRadioButton,
  NRadioGroup,
} from 'naive-ui';
import BaseModal from '@/components/Common/BaseModal.vue';
import BaseDatePicker from '@/components/Common/BaseDatePicker.vue';
import BaseAsyncState from '@/components/Common/BaseAsyncState.vue';
import type { Market } from '@/types/contracts';
import { useHistoryDownloads } from './useHistoryDownloads';

const props = defineProps<{ market: Market; offer?: boolean }>();
const modal = ref<{ close: () => void } | null>(null);
const {
  coverage,
  current,
  active,
  loading,
  submitting,
  error,
  connected,
  mode,
  startDate,
  candleCount,
  submit,
  change,
  refresh,
} = useHistoryDownloads(props.market.symbol_id);
const previousJob = ref<string>();
const requestVisible = computed(
  () =>
    !current.value || (!active.value && previousJob.value === current.value.id),
);
const statusLabels = {
  queued: 'Queued',
  downloading: 'Downloading',
  completed: 'Download complete',
  failed: 'Download failed',
  cancelled: 'Download cancelled',
};
const progressStatus = computed(() => {
  switch (current.value?.status) {
    case 'failed':
      return 'error';
    case 'cancelled':
      return 'warning';
    case 'completed':
      return 'success';
    default:
      return 'default';
  }
});
const percentage = computed(() => {
  const job = current.value;
  if (!job) return 0;
  const total =
    job.candle_count ??
    job.end_exclusive_ms - (job.start_ms ?? job.end_exclusive_ms);
  const progress =
    job.candle_count !== null
      ? job.inserted_count
      : job.end_exclusive_ms - job.cursor_ms;
  return total > 0
    ? Math.max(0, Math.min(100, Math.floor((progress / total) * 100)))
    : 0;
});
function dateDisabled(localTimestamp: number): boolean {
  const day = new Date(localTimestamp);
  const utc = Date.UTC(day.getFullYear(), day.getMonth(), day.getDate());
  const boundary =
    coverage.value?.oldest_timestamp_ms ??
    Math.floor(Date.now() / 60000) * 60000;
  return utc < 0 || utc >= boundary;
}
function timestamp(value: number): string {
  return new Date(value).toISOString().slice(0, 16).replace('T', ' ') + ' UTC';
}
</script>
<style scoped>
.history-download,
.download-status,
label {
  display: grid;
  gap: var(--design-space-sm);
}
.history-download {
  padding: var(--design-space-lg);
  gap: var(--design-space-md);
}
.stored-count,
.actions {
  display: flex;
  align-items: center;
  gap: var(--design-space-sm);
}
.stored-count {
  justify-content: space-between;
}
.actions {
  justify-content: flex-end;
  flex-wrap: wrap;
}
.stored-count,
.download-status {
  font-variant-numeric: tabular-nums;
}
[role='alert'] {
  color: var(--design-color-error);
}
</style>
