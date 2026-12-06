<script setup lang="ts">
import { computed } from 'vue';
const props = defineProps<{ symbol: string }>();
const bars = computed(() =>
  Array.from({ length: 80 }, (_, i) => {
    const shift = props.symbol === 'EUR/USD' ? 0 : 11;
    const price = (n: number) =>
      70 - n * 0.42 + Math.sin((n + shift) / 5) * 11 + Math.sin(n * 1.8) * 4;
    const open = price(i);
    const close = price(i + 1);
    return {
      x: i * 10 + 5,
      open,
      close,
      color: close < open ? '#7dd5b4' : '#f0aaa2',
    };
  }),
);
</script>
<template>
  <section class="chart">
    <header
      ><strong>{{ symbol }}</strong
      ><span>15 min · Bid candles</span></header
    >
    <svg
      viewBox="0 0 800 106"
      preserveAspectRatio="none"
      role="img"
      :aria-label="symbol + ' sample candlestick chart'"
    >
      <path
        d="M0 22H800 M0 50H800 M0 78H800"
        stroke="#293442"
        stroke-width=".7"
      />
      <g
        v-for="bar in bars"
        :key="bar.x"
        :stroke="bar.color"
      >
        <line
          :x1="bar.x"
          :x2="bar.x"
          :y1="Math.min(bar.open, bar.close) - 3"
          :y2="Math.max(bar.open, bar.close) + 3"
        />
        <line
          :x1="bar.x"
          :x2="bar.x"
          :y1="bar.open"
          :y2="bar.close"
          stroke-width="5"
        />
      </g>
    </svg>
  </section>
</template>
<style scoped>
.chart {
  display: flex;
  flex-direction: column;
  min-height: 115px;
  overflow: hidden;
  background: #131a24;
  border: 1px solid var(--design-color-border);
  border-radius: 6px;
}
header {
  display: flex;
  gap: 1rem;
  align-items: baseline;
  padding: 0.75rem 1rem 0;
}
span {
  color: var(--design-color-muted);
  font-size: 0.8rem;
}
svg {
  flex: 1;
  min-height: 70px;
  width: 100%;
}
</style>
