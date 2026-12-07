<script setup lang="ts">
import { computed, ref, watch, onMounted, inject } from 'vue';
import { NButton, NSwitch, NEmpty } from 'naive-ui';
import BaseSelect from '@/components/Common/BaseSelect.vue';
import { listBacktests, listBacktestMembers } from '@/api/backtesterClient';
import type { Backtest, BacktestRun } from '@/types/backtesterContracts';
import { executionLogAvailable } from '../workspace/workspaceExecution';
import { runName, backtestName } from '../backtestWorkspaceRuns';
import { useExecutionLogStore } from '@/stores/executionLogStore';

import { botFlowKey } from './bot-flow/review';
const flow = inject(botFlowKey)!;
const log = useExecutionLogStore();
const groups = ref<Backtest[]>([]);
const runs = ref<BacktestRun[]>([]);
const group = ref(log.selectedRun?.backtest_id ?? null);
const busy = ref(false);
const groupError = ref(false);
const runError = ref(false);
const retry = ref(0);
const showing = computed(
  () => !!log.selectedRun && group.value === log.selectedRun.backtest_id,
);
const selectedSource = computed(() =>
  showing.value
    ? runs.value.find((r) => r.run_id === log.selectedRun?.run_id)
    : undefined,
);
async function loadGroups() {
  groupError.value = false;
  try {
    groups.value = await listBacktests();
  } catch {
    groupError.value = true;
  }
}
onMounted(loadGroups);
watch(
  () => log.selectedRun?.backtest_id,
  (id) => {
    if (id) group.value = id;
  },
);
watch(
  [group, retry],
  async ([id], _, cleanup) => {
    let active = true;
    cleanup(() => {
      active = false;
    });
    runs.value = [];
    runError.value = false;
    if (!id) return;
    busy.value = true;
    try {
      const eligible = (await listBacktestMembers(id, false)).filter(
        executionLogAvailable,
      );
      if (!active) return;
      runs.value = eligible;
      if (eligible.length === 1 && !showing.value) log.selectRun(eligible[0]);
    } catch {
      if (active) runError.value = true;
    } finally {
      if (active) busy.value = false;
    }
  },
  { immediate: true },
);
function choose(id: string) {
  const run = runs.value.find((row) => row.run_id === id);
  if (run) log.selectRun(run);
}
</script>
<template>
  <div class="history-tools">
    <BaseSelect
      aria-label="Backtest"
      placeholder="Choose backtest"
      size="small"
      filterable
      :value="group"
      :options="
        groups.map((g) => ({ label: backtestName(g), value: g.backtest_id }))
      "
      @update:value="group = $event"
    />
    <BaseSelect
      aria-label="Backtest run"
      placeholder="Choose run"
      size="small"
      filterable
      :loading="busy"
      :disabled="!runs.length"
      :value="showing ? log.selectedRun?.run_id : null"
      :options="
        runs.map((run) => ({
          label: runName(run) + ' · ' + run.request.symbols.join(', '),
          value: run.run_id,
        }))
      "
      @update:value="choose"
    />
    <n-button
      size="small"
      v-if="selectedSource"
      @click="
        flow.fromRun(
          selectedSource,
          groups.find((g) => g.backtest_id === group)?.name ?? undefined,
        )
      "
      >Create Bot from Run</n-button
    >
    <n-button
      size="small"
      v-else
      @click="flow.fromRun()"
      >Try sample Run 3</n-button
    >
    <label v-if="showing"
      ><n-switch
        size="small"
        aria-label="Show unexecuted orders"
        :value="log.includeUnexecuted"
        @update:value="log.setIncludeUnexecuted"
      />
      Show unexecuted orders</label
    >
  </div>
  <div
    v-if="groupError || runError"
    class="notice"
    >Couldn’t load {{ groupError ? 'backtests' : 'runs' }}.
    <n-button
      text
      @click="groupError ? loadGroups() : retry++"
      >Retry</n-button
    ></div
  >
  <div
    v-if="showing"
    class="history-scroll"
    ><slot
  /></div>
  <n-empty
    v-else
    class="drawer-empty"
    :description="
      !group
        ? 'Choose a backtest to see its trades.'
        : busy
          ? 'Loading runs…'
          : runs.length
            ? 'Choose a run to see its trades.'
            : 'No completed execution log available.'
    "
  />
</template>
