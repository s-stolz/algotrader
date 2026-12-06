import { flushPromises } from '@vue/test-utils';
import { NInputNumber, NSelect } from 'naive-ui';
import { describe, expect, it, vi } from 'vitest';
import CreationParameterTime from '@/views/creation/CreationParameterTime.vue';
import { fetchStrategyCatalog, previewBacktest } from '@/api/backtesterClient';
import {
  advancePreview,
  catalog,
  creationSetup,
  openDrawer,
} from './creationFixtures';

vi.mock('@/api/backtesterClient', async (importOriginal) => ({
  ...(await importOriginal<typeof import('@/api/backtesterClient')>()),
  fetchStrategyCatalog: vi.fn(),
  fetchBacktestCapabilities: vi.fn(),
  previewBacktest: vi.fn(),
  submitBacktest: vi.fn(),
}));

const cutoffDescription = 'Pending orders expire at the cutoff.';

async function openTimeParameters(startTime = '09:30') {
  const clock = { type: 'str', required: false, nullable: false } as const;
  vi.mocked(fetchStrategyCatalog).mockResolvedValue([
    {
      ...catalog[0],
      parameters: [
        { ...clock, name: 'start', default: startTime, input_format: 'time' },
        {
          ...clock,
          name: 'cutoff',
          display_name: 'Session cutoff',
          default: '00:00',
          input_format: 'time',
          description: cutoffDescription,
        },
      ],
    },
  ]);
  const wrapper = openDrawer();
  await flushPromises();
  const next = [...document.querySelectorAll('button')].find(
    (button) => button.textContent?.trim() === 'Parameters →',
  )!;
  next.click();
  await flushPromises();
  return wrapper;
}

function clockInputs(wrapper: ReturnType<typeof openDrawer>) {
  return wrapper
    .findAllComponents(CreationParameterTime)
    .map((field) => field.get<HTMLInputElement>('input[type="time"]'));
}

describe('session time parameters', () => {
  creationSetup();

  it('displays the default clock times', async () => {
    const wrapper = await openTimeParameters();
    const pickers = clockInputs(wrapper);
    expect(pickers.map((picker) => picker.element.value)).toEqual([
      '09:30',
      '00:00',
    ]);
  });

  it('associates the cutoff label with its time input', async () => {
    const wrapper = await openTimeParameters();
    const [, cutoffPicker] = clockInputs(wrapper);
    const cutoff = document.querySelector<HTMLLabelElement>(
      'label[for="parameter-cutoff"]',
    )!;
    expect(cutoff.control).toBe(cutoffPicker.element);
    expect(cutoff.control?.getAttribute('aria-label')).toBe('Session cutoff');
  });

  it('opens the cutoff description from its help button', async () => {
    await openTimeParameters();
    expect(document.body.textContent).not.toContain(cutoffDescription);
    document
      .querySelector<HTMLElement>('[aria-label="About Session cutoff"]')!
      .click();
    await flushPromises();
    expect(document.body.textContent).toContain(cutoffDescription);
  });

  it('displays and edits clock times in the spring-forward hour', async () => {
    vi.setSystemTime(new Date('2026-03-29T12:00:00+02:00'));
    const wrapper = await openTimeParameters('02:30');
    const [start, cutoff] = clockInputs(wrapper);
    expect(start.element.value).toBe('02:30');
    await start.setValue('02:45');
    await cutoff.setValue('15:45');
    await advancePreview();
    expect(
      vi.mocked(previewBacktest).mock.lastCall?.[0].parameter_axes,
    ).toEqual({
      start: { mode: 'constant', value: '02:45' },
      cutoff: { mode: 'constant', value: '15:45' },
    });
  });

  it('previews a cutoff time added in values mode', async () => {
    const wrapper = await openTimeParameters();
    const mode = wrapper
      .findAllComponents(NSelect)
      .find((s) => s.attributes('data-testid') === 'selections-mode-cutoff')!;
    mode.vm.$emit('update:value', 'values');
    await flushPromises();
    document
      .querySelector<HTMLElement>('[data-testid="selections-add-cutoff"]')!
      .click();
    await flushPromises();
    const [, cutoffValue] = clockInputs(wrapper);
    expect(cutoffValue.attributes('aria-label')).toBe('Session cutoff value 1');
    expect(cutoffValue.attributes('placeholder')).toBe('');
    await cutoffValue.setValue('00:00');
    await advancePreview();
    expect(
      vi.mocked(previewBacktest).mock.lastCall?.[0].parameter_axes.cutoff,
    ).toEqual({
      mode: 'values',
      values: ['00:00'],
    });
  });

  it('previews an overnight range using the selected step unit', async () => {
    const wrapper = await openTimeParameters();
    const mode = wrapper
      .findAllComponents(NSelect)
      .find(
        (select) =>
          select.attributes('data-testid') === 'selections-mode-cutoff',
      )!;
    expect(mode.props('options')).toContainEqual({
      label: 'Range',
      value: 'range',
    });
    mode.vm.$emit('update:value', 'range');
    await flushPromises();
    const [, start, stop] = clockInputs(wrapper);
    expect(start.attributes('aria-label')).toBe('Session cutoff start');
    expect(stop.attributes('aria-label')).toBe('Session cutoff stop');
    await start.setValue('23:00');
    await stop.setValue('01:00');
    await advancePreview();
    const cutoff = () =>
      vi.mocked(previewBacktest).mock.lastCall?.[0].parameter_axes.cutoff;
    expect(cutoff()).toEqual({
      mode: 'range',
      start: '23:00',
      stop: '01:00',
      step: 15,
      unit: 'minutes',
    });
    const step = wrapper
      .findAllComponents(NInputNumber)
      .find(
        (input) =>
          input.props('inputProps')?.['aria-label'] === 'Session cutoff step',
      )!;
    const unit = wrapper
      .findAllComponents(NSelect)
      .find(
        (select) =>
          select.props('inputProps')?.['aria-label'] ===
          'Session cutoff step unit',
      )!;
    step.vm.$emit('update:value', 1);
    unit.vm.$emit('update:value', 'hours');
    await advancePreview();
    expect(cutoff()).toEqual({
      mode: 'range',
      start: '23:00',
      stop: '01:00',
      step: 1,
      unit: 'hours',
    });
  });
});
