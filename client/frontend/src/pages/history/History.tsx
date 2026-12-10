import { useMemo, useState } from 'react';
import { PageHeader } from '../../components/layout/PageHeader';
import { Card } from '../../components/ui/Card';
import { Alert } from '../../components/ui/Alert';
import { Spinner } from '../../components/ui/Spinner';
import { EmptyState } from '../../components/ui/EmptyState';
import { Table, type Column } from '../../components/ui/Table';
import { Input } from '../../components/ui/Input';
import { Select } from '../../components/ui/Select';
import { deviceService } from '../../services/device';
import { useAsyncData } from '../../hooks/useAsyncData';
import {
  telemetryService,
  numericMetrics,
  filterItemsByRange,
  type TelemetryItem,
} from '../../services/telemetry';
import { formatDate } from '../../utils/format';

interface HistoryRow {
  key: string;
  time: string;
  dev_eui: string;
  metric: string;
  value: string;
}

function toIsoStart(date: string): string | undefined {
  if (!date) return undefined;
  return new Date(`${date}T00:00:00`).toISOString();
}

function toIsoEnd(date: string): string | undefined {
  if (!date) return undefined;
  return new Date(`${date}T23:59:59.999`).toISOString();
}

function formatValue(value: unknown): string {
  if (value === null || value === undefined) return '—';
  if (typeof value === 'number') return String(value);
  if (typeof value === 'boolean') return value ? 'true' : 'false';
  if (typeof value === 'string') return value;
  return JSON.stringify(value);
}

const columns: Column<HistoryRow>[] = [
  { key: 'time', header: 'Horário', render: (r) => formatDate(r.time) },
  {
    key: 'dev_eui',
    header: 'Device',
    render: (r) => <span className="font-mono text-xs">{r.dev_eui}</span>,
  },
  { key: 'metric', header: 'Métrica' },
  { key: 'value', header: 'Valor' },
];

export default function History() {
  const {
    data: devicesData,
    error: devicesError,
    loading: devicesLoading,
  } = useAsyncData(deviceService.listAll, []);
  const devices = devicesData ?? [];

  const [selectedDevEui, setSelectedDevEui] = useState('');
  const [fromDate, setFromDate] = useState('');
  const [toDate, setToDate] = useState('');
  const [metric, setMetric] = useState('all');

  const devEui =
    selectedDevEui && devices.some((d) => d.dev_eui === selectedDevEui)
      ? selectedDevEui
      : (devices[0]?.dev_eui ?? '');

  const {
    data: historyData,
    error,
    loading,
  } = useAsyncData(
    () =>
      devEui
        ? telemetryService.historyByDevEui(devEui, {
            from: toIsoStart(fromDate),
            to: toIsoEnd(toDate),
            limit: 200,
          })
        : Promise.resolve({ items: [] as TelemetryItem[], next_cursor: null }),
    [devEui, fromDate, toDate],
  );

  const items = useMemo(() => historyData?.items ?? [], [historyData]);

  const filteredByRange = useMemo(
    () => filterItemsByRange(items, toIsoStart(fromDate), toIsoEnd(toDate)),
    [items, fromDate, toDate],
  );

  const metricOptions = useMemo(() => {
    const metrics = numericMetrics(filteredByRange);
    return [
      { value: 'all', label: 'Todas as métricas' },
      ...metrics.map((m) => ({ value: m, label: m })),
    ];
  }, [filteredByRange]);

  const activeMetric = metricOptions.some((o) => o.value === metric)
    ? metric
    : 'all';

  const rows: HistoryRow[] = useMemo(() => {
    const out: HistoryRow[] = [];
    for (const item of filteredByRange) {
      const entries = Object.entries(item.payload ?? {});
      const selected =
        activeMetric === 'all'
          ? entries
          : entries.filter(([k]) => k === activeMetric);
      for (const [key, value] of selected) {
        out.push({
          key: `${item.dev_eui}-${item.time}-${key}`,
          time: item.time,
          dev_eui: item.dev_eui,
          metric: key,
          value: formatValue(value),
        });
      }
    }
    return out.sort(
      (a, b) => new Date(b.time).getTime() - new Date(a.time).getTime(),
    );
  }, [filteredByRange, activeMetric]);

  return (
    <div className="space-y-6">
      <PageHeader
        title="Histórico"
        description="Consulte a telemetria histórica por dispositivo, período e métrica (UC09)."
      />

      <Card title="Filtros">
        <div className="grid gap-4 sm:grid-cols-2 lg:grid-cols-4">
          <Input
            label="De"
            type="date"
            value={fromDate}
            onChange={(e) => setFromDate(e.target.value)}
          />
          <Input
            label="Até"
            type="date"
            value={toDate}
            onChange={(e) => setToDate(e.target.value)}
          />
          <Select
            label="Dispositivo"
            name="dev_eui"
            value={devEui}
            disabled={devicesLoading || devices.length === 0}
            onChange={(e) => setSelectedDevEui(e.target.value)}
            options={
              devices.length > 0
                ? devices.map((d) => ({
                    value: d.dev_eui,
                    label: d.nickname
                      ? `${d.nickname} (${d.dev_eui})`
                      : d.dev_eui,
                  }))
                : [{ value: '', label: 'Nenhum dispositivo' }]
            }
          />
          <Select
            label="Métrica"
            name="metric"
            value={activeMetric}
            disabled={filteredByRange.length === 0}
            onChange={(e) => setMetric(e.target.value)}
            options={metricOptions}
          />
        </div>
      </Card>

      <Card title="Telemetria">
        {devicesLoading && (
          <div className="flex justify-center py-8">
            <Spinner size="lg" />
          </div>
        )}

        {!devicesLoading && devicesError && (
          <Alert variant="error">{devicesError}</Alert>
        )}

        {!devicesLoading && !devicesError && devices.length === 0 && (
          <EmptyState
            title="Nenhum dispositivo encontrado"
            description="Provisione um device para consultar o histórico."
          />
        )}

        {!devicesLoading && !devicesError && devices.length > 0 && loading && (
          <div className="flex justify-center py-8">
            <Spinner size="lg" />
          </div>
        )}

        {!devicesLoading &&
          !devicesError &&
          devices.length > 0 &&
          !loading &&
          error && <Alert variant="error">{error}</Alert>}

        {!devicesLoading &&
          !devicesError &&
          devices.length > 0 &&
          !loading &&
          !error &&
          rows.length === 0 && (
            <EmptyState
              title="Sem dados para os filtros"
              description="Ajuste o período, dispositivo ou métrica para ver leituras."
            />
          )}

        {!devicesLoading &&
          !devicesError &&
          devices.length > 0 &&
          !loading &&
          !error &&
          rows.length > 0 && (
            <Table columns={columns} rows={rows} rowKey={(r) => r.key} />
          )}
      </Card>
    </div>
  );
}
