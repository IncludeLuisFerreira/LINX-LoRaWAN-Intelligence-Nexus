export interface NumberCardProps {
  value: number | null | undefined;
  unit?: string | null;
  label?: string | null;
  caption?: string | null;
}

export function NumberCard({ value, unit, label, caption }: NumberCardProps) {
  const numeric =
    typeof value === 'number' && Number.isFinite(value) ? value : null;

  return (
    <div
      data-testid="number-card"
      className="flex flex-col items-center rounded-lg border border-border bg-white p-4"
    >
      {label != null && (
        <div className="text-sm font-medium text-slate-700">{label}</div>
      )}
      <div className="text-2xl font-semibold text-slate-800">
        {numeric != null ? `${numeric}${unit != null ? ` ${unit}` : ''}` : '—'}
      </div>
      {caption != null && <div className="text-xs text-muted">{caption}</div>}
    </div>
  );
}
