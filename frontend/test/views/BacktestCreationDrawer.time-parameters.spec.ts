import { flushPromises } from '@vue/test-utils';
import { NSelect, NTimePicker } from 'naive-ui';
import { describe, expect, it, vi } from 'vitest';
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

async function openTimeParameters() {
  const clock = { type: 'str', required: false, nullable: false } as const;
  vi.mocked(fetchStrategyCatalog).mockResolvedValue([
    {
      ...catalog[0],
      parameters: [
        { ...clock, name: 'start', default: '09:30', input_format: 'time' },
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

describe('session time parameters', () => {
  creationSetup();

  it('displays the default clock times', async () => {
    const wrapper = await openTimeParameters();
    const pickers = wrapper.findAllComponents(NTimePicker);
    expect(pickers.map((picker) => picker.props('formattedValue'))).toEqual([
      '09:30',
      '00:00',
    ]);
  });

  it('associates the cutoff label with its time input', async () => {
    const wrapper = await openTimeParameters();
    const [, cutoffPicker] = wrapper.findAllComponents(NTimePicker);
    const cutoff = document.querySelector<HTMLLabelElement>(
      'label[for="parameter-cutoff"]',
    )!;
    expect(cutoff.control).toBe(cutoffPicker.get('input').element);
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

  it('previews edited clock times as constants', async () => {
    const wrapper = await openTimeParameters();
    const [start, cutoff] = wrapper.findAllComponents(NTimePicker);
    start.vm.$emit('update:formattedValue', '00:00');
    cutoff.vm.$emit('update:formattedValue', '15:45');
    await advancePreview();
    expect(
      vi.mocked(previewBacktest).mock.lastCall?.[0].parameter_axes,
    ).toEqual({
      start: { mode: 'constant', value: '00:00' },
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
    const [, cutoffValue] = wrapper.findAllComponents(NTimePicker);
    expect(cutoffValue.get('input').attributes('aria-label')).toBe(
      'Session cutoff value 1',
    );
    cutoffValue.vm.$emit('update:formattedValue', '00:00');
    await advancePreview();
    expect(
      vi.mocked(previewBacktest).mock.lastCall?.[0].parameter_axes.cutoff,
    ).toEqual({
      mode: 'values',
      values: ['00:00'],
    });
  });
});
