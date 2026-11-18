import { flushPromises, mount } from '@vue/test-utils';
import { expect, it, vi } from 'vitest';
import {
  fetchStrategyFolders,
  reloadPrivateStrategies,
} from '@/api/backtesterClient';
import StrategyFolders from '@/views/creation/StrategyFolders.vue';

vi.mock('@/api/backtesterClient', () => ({
  fetchStrategyFolders: vi.fn(),
  reloadPrivateStrategies: vi.fn(),
}));

it('shows host paths and reports per-file errors while refreshing the catalog', async () => {
  vi.mocked(fetchStrategyFolders).mockResolvedValue({
    examples: '/release/examples',
    private: '/data/strategies',
  });
  vi.mocked(reloadPrivateStrategies).mockResolvedValue([
    'broken.py: invalid syntax',
  ]);
  const wrapper = mount(StrategyFolders, {
    global: {
      stubs: { BacktestFieldHelp: { template: '<div><slot /></div>' } },
    },
  });
  await flushPromises();
  expect(wrapper.text()).toContain('/release/examples');
  expect(wrapper.text()).toContain('/data/strategies');
  await wrapper.get('button').trigger('click');
  await flushPromises();
  expect(wrapper.emitted('reload')).toHaveLength(1);
  expect(wrapper.get('[role="status"]').text()).toContain(
    'broken.py: invalid syntax',
  );
  wrapper.unmount();
});
