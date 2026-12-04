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

describe('session time parameters', () => {
  creationSetup();

  it('edits fixed and swept clock times and opens help beside the label', async () => {
    const description = 'Pending orders expire at the cutoff.';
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
            description,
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
    const pickers = () => wrapper.findAllComponents(NTimePicker);
    expect(pickers().map((p) => p.props('formattedValue'))).toEqual([
      '09:30',
      '00:00',
    ]);
    const cutoff = document.querySelector<HTMLLabelElement>(
      'label[for="parameter-cutoff"]',
    )!;
    expect(cutoff.control).toBe(pickers()[1].get('input').element);
    expect(cutoff.control?.getAttribute('aria-label')).toBe('Session cutoff');
    expect(document.body.textContent).not.toContain(description);
    document
      .querySelector<HTMLElement>('[aria-label="About Session cutoff"]')!
      .click();
    await flushPromises();
    expect(document.body.textContent).toContain(description);
    pickers()[0].vm.$emit('update:formattedValue', '00:00');
    pickers()[1].vm.$emit('update:formattedValue', '15:45');
    await advancePreview();
    expect(
      vi.mocked(previewBacktest).mock.lastCall?.[0].parameter_axes,
    ).toEqual({
      start: { mode: 'constant', value: '00:00' },
      cutoff: { mode: 'constant', value: '15:45' },
    });
    const mode = wrapper
      .findAllComponents(NSelect)
      .find((s) => s.attributes('data-testid') === 'selections-mode-cutoff')!;
    mode.vm.$emit('update:value', 'values');
    await flushPromises();
    document
      .querySelector<HTMLElement>('[data-testid="selections-add-cutoff"]')!
      .click();
    await flushPromises();
    expect(pickers()[1].get('input').attributes('aria-label')).toBe(
      'Session cutoff value 1',
    );
    pickers()[1].vm.$emit('update:formattedValue', '00:00');
    await advancePreview();
    expect(
      vi.mocked(previewBacktest).mock.lastCall?.[0].parameter_axes.cutoff,
    ).toEqual({
      mode: 'values',
      values: ['00:00'],
    });
  });
});
