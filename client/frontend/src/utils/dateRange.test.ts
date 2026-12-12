import { describe, expect, it } from 'vitest';
import { endOfDayIso, resolveDateRange, startOfDayIso } from './dateRange';

const localStart = (year: number, month: number, day: number) =>
  new Date(year, month - 1, day, 0, 0, 0, 0).toISOString();
const localEnd = (year: number, month: number, day: number) =>
  new Date(year, month - 1, day, 23, 59, 59, 999).toISOString();

describe('startOfDayIso / endOfDayIso', () => {
  it('anchors the selected calendar day in the local timezone', () => {
    expect(startOfDayIso('2026-12-12')).toBe(localStart(2026, 12, 12));
    expect(endOfDayIso('2026-12-12')).toBe(localEnd(2026, 12, 12));
  });

  it('returns undefined for empty or malformed dates', () => {
    expect(startOfDayIso('')).toBeUndefined();
    expect(endOfDayIso('')).toBeUndefined();
    expect(startOfDayIso('12/12/2026')).toBeUndefined();
    expect(endOfDayIso('2026-13-01')).toBeUndefined();
  });

  it('rejects impossible calendar days instead of rolling them over', () => {
    expect(startOfDayIso('2026-02-31')).toBeUndefined();
    expect(endOfDayIso('2026-04-31')).toBeUndefined();
  });
});

describe('resolveDateRange', () => {
  it('keeps open bounds as undefined', () => {
    expect(resolveDateRange('', '')).toEqual({
      from: undefined,
      to: undefined,
    });
    expect(resolveDateRange('2026-12-01', '')).toEqual({
      from: localStart(2026, 12, 1),
      to: undefined,
    });
  });

  it('rejects an inverted range', () => {
    expect(resolveDateRange('2026-12-12', '2026-12-01')).toEqual({
      from: localStart(2026, 12, 12),
      to: localEnd(2026, 12, 1),
      error: 'A data inicial não pode ser posterior à data final.',
    });
  });

  it('reports invalid dates with a specific message', () => {
    expect(resolveDateRange('2026-02-31', '')).toEqual({
      to: undefined,
      error: 'Data inicial inválida.',
    });
    expect(resolveDateRange('', '2026-02-31')).toEqual({
      from: undefined,
      error: 'Data final inválida.',
    });
  });

  it('accepts a same-day range', () => {
    expect(resolveDateRange('2026-12-12', '2026-12-12')).toEqual({
      from: localStart(2026, 12, 12),
      to: localEnd(2026, 12, 12),
    });
  });
});
