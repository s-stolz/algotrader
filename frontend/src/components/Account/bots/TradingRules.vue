<script setup lang="ts">
import { NInput, NInputNumber, NCheckbox } from 'naive-ui';
import BaseSelect from '@/components/Common/BaseSelect.vue';
import BaseTimePicker from '@/components/Common/BaseTimePicker.vue';
import { directionOptions } from '@/views/creation/creationOptions';
import {
  formatScheduleMinute,
  type DailyTradingSchedule,
} from '@/types/backtest/schedule';
import { scheduleFields, type TradingRules } from './tradingRules';
const rules = defineModel<TradingRules>({ required: true });
function setTime(key: keyof DailyTradingSchedule, value: string | null) {
  if (!rules.value.schedule || !value) return;
  const [hours, minutes] = value.split(':').map(Number);
  rules.value.schedule[key] = hours * 60 + minutes;
}
</script>
<template>
  <label
    >Allowed directions<BaseSelect
      v-model:value="rules.directions"
      :options="directionOptions"
  /></label>
  <label
    >Daily entry limit<n-input-number
      v-model:value="rules.entryLimit"
      :min="1"
      :precision="0"
      clearable
      placeholder="Unlimited"
  /></label>
  <label
    >Maximum position quantity<n-input
      :value="rules.maxQuantity"
      :input-props="{
        inputmode: 'decimal',
        'aria-label': 'Maximum position quantity',
      }"
      @update:value="rules.maxQuantity = $event || null"
      clearable
      placeholder="Unlimited"
  /></label>
  <label class="bot-wide"
    ><n-checkbox
      :checked="!!rules.schedule"
      @update:checked="
        rules.schedule = $event
          ? {
              entry_start_minute_utc: 0,
              last_entry_minute_utc: 720,
              exit_minute_utc: 1020,
            }
          : null
      "
      >Daily trading schedule</n-checkbox
    ></label
  >
  <template v-if="rules.schedule">
    <label
      v-for="field in scheduleFields"
      :key="field.key"
      >{{ field.label
      }}<BaseTimePicker
        :formatted-value="formatScheduleMinute(rules.schedule[field.key])"
        format="HH:mm"
        value-format="HH:mm"
        :clearable="false"
        @update:formatted-value="setTime(field.key, $event)"
    /></label>
  </template>
</template>
