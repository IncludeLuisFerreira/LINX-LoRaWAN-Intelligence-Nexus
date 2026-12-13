export const DEFAULT_GAUGE_RANGES: Record<string, [number, number]> = {
  '%': [0, 100],
  '°C': [-20, 60],
  hPa: [950, 1050],
};

export interface GaugeRangeOptions {
  minValue?: number | null;
  maxValue?: number | null;
  unit?: string | null;
  values: number[];
}

export interface GaugeRange {
  min: number;
  max: number;
}

/**
 * Resolve a faixa do gauge em cascata: perfil (`minValue`/`maxValue`) →
 * padrão por unidade → derivado dos dados com folga de 10%. Nunca assume
 * `0..100` fixo para uma grandeza qualquer (#409).
 */
export function resolveGaugeRange(options: GaugeRangeOptions): GaugeRange {
  const { minValue, maxValue, unit, values } = options;

  if (minValue != null && maxValue != null && minValue < maxValue) {
    return { min: minValue, max: maxValue };
  }

  if (unit != null && DEFAULT_GAUGE_RANGES[unit]) {
    const [min, max] = DEFAULT_GAUGE_RANGES[unit];
    return { min, max };
  }

  const numeric = values.filter((value) => Number.isFinite(value));
  if (numeric.length === 0) {
    return { min: 0, max: 100 };
  }

  const dataMin = Math.min(...numeric);
  const dataMax = Math.max(...numeric);
  const pad = dataMin === dataMax ? Math.abs(dataMin) * 0.1 || 1 : (dataMax - dataMin) * 0.1;
  return { min: dataMin - pad, max: dataMax + pad };
}
