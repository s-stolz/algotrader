import { describe, expect, it } from 'vitest';
import { effectScope, shallowRef } from 'vue';
import { isBacktest } from '@/types/backtest/backtests';
import { useParameterHeatmap } from '@/views/workspace/heatmap/useParameterHeatmap';
import { savedHeatmap } from './heatmapFixtures';
describe('heatmap controls', () => {
  it('initializes fixed inputs and retains controls through refresh and swaps', () => {
    const { accepted, runs } = savedHeatmap();
    const saved = shallowRef({ backtest: accepted, runs });
    const scope = effectScope();
    const model = scope.run(() => useParameterHeatmap(saved))!;
    expect([model.x.value, model.y.value, model.metric.value]).toEqual([
      null,
      null,
      null,
    ]);
    expect(model.ready.value).toBe(false);
    model.x.value = 'parameter:fast';
    model.y.value = 'parameter:slow';
    model.metric.value = 'return';
    expect(model.cells.value).toHaveLength(6);
    expect(model.fixedDimensions.value.map((field) => field.key)).toEqual([
      'parameter:choice',
    ]);
    model.fixed.value['parameter:choice'] = '"two"';
    const previous = model.cells.value.find((cell) => cell.run)?.run?.run_id;
    model.swap();
    expect(model.cells.value.find((cell) => cell.run)?.run?.run_id).toBe(
      previous,
    );
    saved.value = { backtest: { ...accepted }, runs: [...runs] };
    expect(model.fixed.value['parameter:choice']).toBe('"two"');
    expect(model.metric.value).toBe('return');
    expect(model.bounds.value).toEqual([-10.12345, 1000]);
    saved.value = {
      backtest: { ...accepted, backtest_id: 'B' },
      runs: runs.map((run) => ({ ...run, backtest_id: 'B' })),
    };
    expect([model.x.value, model.y.value, model.metric.value]).toEqual([
      null,
      null,
      null,
    ]);
    expect(model.fixed.value['parameter:choice']).toBe('"1"');
    scope.stop();
  });
  it.each(['str', 'bool'] as const)(
    'plots a %s parameter against a numeric parameter',
    (type) => {
      const { accepted, runs } = savedHeatmap();
      if (type === 'bool') {
        accepted.strategy_metadata.parameters[2].type = 'bool';
        accepted.accepted_definition.normalized_selections.parameters.choice.values =
          [true, false];
        runs.forEach((run) => {
          run.request.strategy.parameters.choice =
            run.request.strategy.parameters.choice === '1';
        });
      }
      const scope = effectScope();
      const model = scope.run(() =>
        useParameterHeatmap(shallowRef({ backtest: accepted, runs })),
      )!;
      model.x.value = 'parameter:choice';
      model.y.value = 'parameter:fast';
      model.metric.value = 'return';
      expect(
        model.xDimension.value?.options.map((option) => option.label),
      ).toEqual(type === 'bool' ? ['true', 'false'] : ['1', 'two']);
      expect(
        model.cells.value
          .filter((cell) => cell.run)
          .map((cell) => cell.run?.run_id),
      ).toEqual([runs[1].run_id, runs[0].run_id]);
      scope.stop();
    },
  );
  it('keeps a varying candle timeframe fixed when only one strategy parameter varies', () => {
    const { accepted, runs } = savedHeatmap();
    const selections = accepted.accepted_definition.normalized_selections;
    selections.timeframes.push('H1');
    selections.parameters.slow.values = [20];
    selections.parameters.choice.values = ['1'];
    accepted.raw_count = 6;
    accepted.excluded_count = accepted.raw_count - runs.length;
    runs.forEach((run) => {
      run.request.strategy.parameters.slow = 20;
      run.request.strategy.parameters.choice = '1';
    });
    expect(isBacktest(accepted)).toBe(true);
    const scope = effectScope();
    const model = scope.run(() =>
      useParameterHeatmap(shallowRef({ backtest: accepted, runs })),
    )!;
    expect(model.adapted.value.error).toBeNull();
    expect(model.axes.value.map((field) => field.key)).toEqual([
      'parameter:fast',
    ]);
    model.x.value = 'parameter:fast';
    expect(model.fixedDimensions.value.map((field) => field.key)).toEqual([
      'timeframe',
    ]);
    model.y.value = 'timeframe';
    model.metric.value = 'return';
    expect(model.ready.value).toBe(false);
    expect(model.cells.value).toEqual([]);
    scope.stop();
  });
});
