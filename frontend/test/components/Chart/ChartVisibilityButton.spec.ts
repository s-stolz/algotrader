import { mount } from '@vue/test-utils';
import { expect, it } from 'vitest';
import ChartVisibilityButton from '@/components/Chart/ChartVisibilityButton.vue';

it('returns to its resting icon color after a click with the pointer away', async () => {
  const wrapper = mount(ChartVisibilityButton, {
    attachTo: document.body,
    props: { subject: 'RSI' },
  });
  try {
    const button = wrapper.get('button');
    const resting = getComputedStyle(button.element).color;
    button.element.focus();
    await button.trigger('click');
    await wrapper.setProps({ hidden: true });
    expect(document.activeElement).toBe(button.element);
    expect(button.attributes('aria-label')).toBe('Show RSI');
    expect(getComputedStyle(button.element).color).toBe(resting);
  } finally {
    wrapper.unmount();
  }
});
