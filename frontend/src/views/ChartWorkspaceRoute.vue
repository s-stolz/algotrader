<script setup lang="ts">
import { defineAsyncComponent, computed } from 'vue';
import { useRoute } from 'vue-router';
import { lazyComponent } from '@/components/Common/lazyComponent';

const Chart = lazyComponent(() => import('./ChartView.vue'), 'Chart');
const prototype = import.meta.env.DEV
  ? defineAsyncComponent(
      () => import('./live-account-prototype/AccountPrototype.vue'),
    )
  : null;
const route = useRoute();
const showPrototype = computed(
  () => prototype && ['A', 'B', 'C'].includes(String(route.query.variant)),
);
</script>
<template>
  <component
    :is="prototype"
    v-if="showPrototype"
  />
  <Chart v-else />
</template>
