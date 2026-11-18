<script setup lang="ts">
import { onMounted, ref } from 'vue';
import { NButton } from 'naive-ui';
import {
  fetchStrategyFolders,
  reloadPrivateStrategies,
} from '@/api/backtesterClient';
import BacktestFieldHelp from '../BacktestFieldHelp.vue';

const emit = defineEmits<{ reload: [] }>();
const folders = ref<Awaited<ReturnType<typeof fetchStrategyFolders>>>(null);
const pending = ref(false);
const messages = ref<string[]>([]);

onMounted(async () => {
  try {
    folders.value = await fetchStrategyFolders();
  } catch (error) {
    messages.value = [
      error instanceof Error
        ? error.message
        : 'Could not load strategy folders',
    ];
  }
});

async function reload() {
  pending.value = true;
  try {
    const errors = await reloadPrivateStrategies();
    emit('reload');
    messages.value = errors.length ? errors : ['Strategies reloaded.'];
  } catch (error) {
    messages.value = [
      error instanceof Error ? error.message : 'Could not reload strategies',
    ];
  } finally {
    pending.value = false;
  }
}
</script>
<template>
  <BacktestFieldHelp
    v-if="folders"
    label="strategy folders"
  >
    <p
      >Example strategies<br /><code>{{ folders.examples }}</code></p
    >
    <p
      >Your strategies<br /><code>{{ folders.private }}</code></p
    >
    <p
      >Save a Python file in your strategies folder, then reload. Give each
      copied example its own strategy ID.</p
    >
  </BacktestFieldHelp>
  <n-button
    v-if="folders"
    size="small"
    :loading="pending"
    @click="reload"
    >Reload strategies</n-button
  >
  <span
    v-if="messages.length"
    role="status"
    class="reload-status"
    >{{ messages.join('\n') }}</span
  >
</template>
<style scoped>
code {
  overflow-wrap: anywhere;
}
.reload-status {
  white-space: pre-line;
}
</style>
