export interface GaugeChartProps {
  value: number | null | undefined;
  min: number;
  max: number;
  unit?: string | null;
  label?: string | null;
  caption?: string | null;
}

const RADIUS = 40;
// Comprimento do semicírculo (180°) do gauge.
const SEMICIRCLE = Math.PI * RADIUS;

/** Arco de fundo do gauge (semicírculo superior). */
function arcPath(): string {
  return `M 10 55 A ${RADIUS} ${RADIUS} 0 0 1 90 55`;
}

export function GaugeChart({
  value,
  min,
  max,
  unit,
  label,
  caption,
}: GaugeChartProps) {
  const numeric =
    typeof value === 'number' && Number.isFinite(value) ? value : null;
  const ratio =
    numeric != null && max > min
      ? Math.min(1, Math.max(0, (numeric - min) / (max - min)))
      : 0;

  return (
    <div data-testid="gauge-chart" className="flex flex-col items-center">
      {label != null && (
        <div className="text-sm font-medium text-slate-700">{label}</div>
      )}
      <svg viewBox="0 0 100 60" className="w-full" role="img">
        <path
          d={arcPath()}
          fill="none"
          stroke="#e2e8f0"
          strokeWidth="10"
          strokeLinecap="round"
        />
        <path
          d={arcPath()}
          fill="none"
          stroke="#4f46e5"
          strokeWidth="10"
          strokeLinecap="round"
          strokeDasharray={`${ratio * SEMICIRCLE} ${SEMICIRCLE}`}
        />
      </svg>
      <div className="text-xl font-semibold text-slate-800">
        {numeric != null ? `${numeric}${unit != null ? ` ${unit}` : ''}` : '—'}
      </div>
      {caption != null && <div className="text-xs text-muted">{caption}</div>}
    </div>
  );
}
