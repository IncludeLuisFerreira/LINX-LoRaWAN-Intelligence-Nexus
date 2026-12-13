import { describe, expect, it } from 'vitest';
import { resolveGaugeRange } from './gaugeScale';

describe('resolveGaugeRange', () => {
  it('uses profile min/max first', () => {
    expect(
      resolveGaugeRange({
        minValue: -20,
        maxValue: 60,
        unit: '°C',
        values: [20],
      }),
    ).toEqual({ min: -20, max: 60 });
  });

  it('falls back to per-unit default', () => {
    expect(resolveGaugeRange({ unit: '%', values: [50] })).toEqual({
      min: 0,
      max: 100,
    });
  });

  it('derives from data when nothing declared', () => {
    const { min, max } = resolveGaugeRange({ unit: null, values: [21, 23, 22] });
    expect(min).toBeLessThan(21);
    expect(max).toBeGreaterThan(23);
  });
});
