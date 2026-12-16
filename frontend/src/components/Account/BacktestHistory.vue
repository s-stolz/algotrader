<script setup lang="ts">
import { computed, ref, watch } from 'vue';
import { NButton, NEmpty } from 'naive-ui';
import BaseSelect from '@/components/Common/BaseSelect.vue';
import { listBacktests, listBacktestMembers } from '@/api/backtesterClient';
import type { Backtest, BacktestRun } from '@/types/backtesterContracts';
import { executionLogAvailable } from '@/views/workspace/workspaceExecution';
import { runName, backtestName } from '@/views/backtestWorkspaceRuns';
import { useExecutionLogStore } from '@/stores/executionLogStore';

const props = defineProps<{ visible: boolean }>();
const log = useExecutionLogStore();
const groups = ref<Backtest[]>([]);
const runs = ref<BacktestRun[]>([]);
const group = ref(log.selectedRun?.backtest_id ?? null);
const busy = ref(false);
const loadingGroups = ref(false);
const groupError = ref(false);
const runError = ref(false);
const retry = ref(0);
const showing = computed(
  () => !!log.selectedRun && group.value === log.selectedRun.backtest_id,
);
const retryGroups = ref(0);
watch(
  [() => props.visible, retryGroups],
  async ([visible], _, cleanup) => {
    if (!visible) return;
    let active = true;
    cleanup(() => {
      active = false;
    });
    loadingGroups.value = true;
    groupError.value = false;
    try {
      const result = await listBacktests();
      if (active) groups.value = result;
    } catch {
      if (active) groupError.value = true;
    } finally {
      if (active) loadingGroups.value = false;
    }
  },
  { immediate: true },
);
watch(
  () => log.selectedRun,
  (run) => {
    if (run) group.value = run.backtest_id;
  },
);
watch(
  [group, retry, () => props.visible],
  async ([id, , visible], _, cleanup) => {
    if (!visible) return;
    let active = true;
    cleanup(() => {
      active = false;
    });
    runs.value = [];
    runError.value = false;
    busy.value = false;
    if (!id) return;
    busy.value = true;
    try {
      const eligible = (await listBacktestMembers(id, false)).filter(
        executionLogAvailable,
      );
      if (!active) return;
      runs.value = eligible;
    } catch {
      if (active) runError.value = true;
    } finally {
      if (active) busy.value = false;
    }
  },
  { immediate: true },
);
const historyPrompt = computed(() => {
  if (!group.value) {
    if (loadingGroups.value) return 'Loading backtests…';
    return groups.value.length
      ? 'Choose a backtest to see its trades.'
      : 'No backtests available.';
  }
  if (busy.value) return 'Loading runs…';
  return runs.value.length
    ? 'Choose a run to see its trades.'
    : 'No completed execution log available.';
});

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
      :loading="loadingGroups"
      :disabled="!groups.length"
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
  </div>
  <div
    v-if="groupError || runError"
    class="notice"
    >Couldn’t load {{ groupError ? 'backtests' : 'runs' }}.
    <n-button
      text
      @click="groupError ? retryGroups++ : retry++"
      >Retry</n-button
    ></div
  >
  <div
    v-show="showing"
    class="history-scroll"
    ><slot
  /></div>
  <n-empty
    v-if="!showing && !groupError && !runError"
    class="drawer-empty"
    :description="historyPrompt"
  />
</template>
