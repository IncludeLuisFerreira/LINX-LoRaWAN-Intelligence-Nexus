import { useCallback, useState } from 'react';
import { useLocation, useParams } from 'react-router-dom';
import { deviceService, type DeviceOutput } from '../../services/device';
import {
  telemetryService,
  numericMetrics,
  buildSeries,
  appendItem,
  capItems,
  type TelemetryHistory,
  type TelemetryItem,
  type SeriesInput,
} from '../../services/telemetry';
import { useAsyncData } from '../../hooks/useAsyncData';
import { useTelemetrySocket } from '../../hooks/useTelemetrySocket';
import { useTelemetryPolling } from '../../hooks/useTelemetryPolling';
import { formatDate } from '../../utils/format';
import { PageHeader } from '../../components/layout/PageHeader';
import { Breadcrumbs } from '../../components/ui/Breadcrumbs';
import { Card } from '../../components/ui/Card';
import { Select } from '../../components/ui/Select';
import { Alert } from '../../components/ui/Alert';
import { Spinner } from '../../components/ui/Spinner';
import { EmptyState } from '../../components/ui/EmptyState';
import { TelemetryLineChart } from '../../components/charts/TelemetryLineChart';
import { GaugeChart } from '../../components/charts/GaugeChart';
import { NumberCard } from '../../components/charts/NumberCard';
import { resolveGaugeRange } from '../../components/charts/gaugeScale';

const ALL_DEVICES = '__all__';
const EMPTY_HISTORY: TelemetryHistory = { items: [], next_cursor: null };
const EMPTY_LIVE_ITEMS: TelemetryItem[] = [];
// Tetos da janela de tempo real: em sessao longa com uplinks frequentes,
// liveItems cresceria sem limite e appendItem reordenaria O(n log n) por
// evento. Mantemos so os itens mais recentes; o historico REST ja traz o
// passado, entao o overlay ao vivo nao precisa ser sem teto.
const MAX_LIVE_ITEMS = 500;

// Heurística de fallback para campos numéricos sem linha em telemetry_field.
// Só é aplicada a campos não mapeados (#409).
const HEURISTIC_FIELDS: Record<
  string,
  { unit: string; chart_type: 'gauge' | 'number' }
> = {
  temperature: { unit: '°C', chart_type: 'gauge' },
  humidity: { unit: '%', chart_type: 'gauge' },
  battery: { unit: '%', chart_type: 'number' },
  pressure: { unit: 'hPa', chart_type: 'number' },
};

/** Valor numérico mais recente do campo (por timestamp), ou `null`. */
function latestValue(
  items: TelemetryItem[],
  fieldName: string,
): number | null {
  let latestMs = Number.NEGATIVE_INFINITY;
  let latest: number | null = null;
  for (const item of items) {
    const value = item.payload?.[fieldName];
    const ms = Date.parse(item.time);
    if (
      typeof value === 'number' &&
      Number.isFinite(value) &&
      !Number.isNaN(ms) &&
      ms >= latestMs
    ) {
      latestMs = ms;
      latest = value;
    }
  }
  return latest;
}

interface DeviceHistory {
  devEui: string;
  history: TelemetryHistory;
}

async function loadHistories(
  devices: DeviceOutput[],
): Promise<DeviceHistory[]> {
  const results = await Promise.allSettled(
    devices.map((device) => telemetryService.history(device.dev_eui)),
  );
  if (results.length > 0 && results.every((result) => result.status === 'rejected')) {
    throw (results[0] as PromiseRejectedResult).reason;
  }
  return devices.map((device, index) => {
    const result = results[index];
    return {
      devEui: device.dev_eui,
      history:
        result.status === 'fulfilled' ? result.value : EMPTY_HISTORY,
    };
  });
}

function renderFieldWidget(
  key: string,
  label: string,
  unit: string | null,
  chartType: 'line' | 'gauge' | 'number',
  minValue: number | null,
  maxValue: number | null,
  items: TelemetryItem[],
) {
  const series = buildSeries(items, key);
  const value = latestValue(items, key);

  if (chartType === 'gauge') {
    const { min, max } = resolveGaugeRange({
      minValue,
      maxValue,
      unit,
      values: series.map((point) => point.value),
    });
    return (
      <GaugeChart
        key={key}
        value={value}
        min={min}
        max={max}
        unit={unit}
        label={label}
      />
    );
  }

  if (chartType === 'number') {
    return <NumberCard key={key} value={value} unit={unit} label={label} />;
  }

  return (
    <div key={key}>
      <div className="text-sm font-medium text-slate-700">{label}</div>
      <TelemetryLineChart series={[{ key, label, data: series }]} />
    </div>
  );
}

export default function Dashboard() {
  const { appId = '' } = useParams();
  const location = useLocation();
  const appName = (location.state as { appName?: string } | null)?.appName;

  const {
    data: devicesData,
    error: devicesError,
    loading: devicesLoading,
    reload: reloadDevices,
  } = useAsyncData(() => deviceService.listByApp(appId), [appId]);

  const devices = devicesData ?? [];
  const [selectedDevEui, setSelectedDevEui] = useState('');
  const [metric, setMetric] = useState('');

  const activeDevEui =
    selectedDevEui === ALL_DEVICES
      ? ALL_DEVICES
      : devices.some((device) => device.dev_eui === selectedDevEui)
        ? selectedDevEui
        : (devices[0]?.dev_eui ?? '');

  const [live, setLive] = useState<{ appId: string; items: TelemetryItem[] }>(
    () => ({ appId, items: [] }),
  );

  const handleLiveItem = useCallback(
    (item: TelemetryItem) => {
      if (item.app_id && item.app_id !== appId) return;
      setLive((previous) => {
        const stale = previous.appId !== appId;
        const base = stale ? EMPTY_LIVE_ITEMS : previous.items;
        const next = appendItem(base, item);
        // Dedupe: appendItem devolve a mesma referencia; preserva o objeto de
        // estado para o React nao re-renderizar sem necessidade. Troca de app
        // sempre reseed (stale), mesmo no caso extremo de duplicata.
        if (!stale && next === base) return previous;
        // Mantem so os MAX_LIVE_ITEMS mais recentes (next ja vem ordenado por
        // time); teto da janela ao vivo para sessoes longas.
        return { appId, items: capItems(next, MAX_LIVE_ITEMS) };
      });
    },
    [appId],
  );

  const wsStatus = useTelemetrySocket(appId, handleLiveItem);

  // Fallback REST: só com um device específico selecionado (modo "Todos os
  // devices" fica de fora para não disparar N feeds globais por tick).
  useTelemetryPolling(
    activeDevEui,
    wsStatus === 'offline' && activeDevEui !== ALL_DEVICES,
    handleLiveItem,
  );

  const liveItems = live.appId === appId ? live.items : EMPTY_LIVE_ITEMS;

  const {
    data: history,
    error: historyError,
    loading: historyLoading,
    reload: reloadHistory,
  } = useAsyncData(
    () => {
      if (activeDevEui === ALL_DEVICES) return loadHistories(devices);
      if (activeDevEui)
        return telemetryService
          .history(activeDevEui)
          .then((result) => [{ devEui: activeDevEui, history: result }]);
      return Promise.resolve([] as DeviceHistory[]);
    },
    [appId, activeDevEui, devices.length],
  );

  const entries = history ?? [];

  const liveByDevEui = new Map<string, TelemetryItem[]>();
  for (const item of liveItems) {
    const bucket = liveByDevEui.get(item.dev_eui);
    if (bucket) bucket.push(item);
    else liveByDevEui.set(item.dev_eui, [item]);
  }

  const combinedEntries: DeviceHistory[] = entries.map((entry) => {
    const live = liveByDevEui.get(entry.devEui) ?? [];
    return {
      devEui: entry.devEui,
      history: {
        next_cursor: entry.history.next_cursor,
        items: live.reduce(
          (acc, item) => appendItem(acc, item),
          entry.history.items,
        ),
      },
    };
  });

  const items = combinedEntries.flatMap((entry) => entry.history.items);
  const metrics = numericMetrics(items);
  const activeMetric = metrics.includes(metric) ? metric : (metrics[0] ?? '');

  const labelFor = (devEui: string) =>
    devices.find((device) => device.dev_eui === devEui)?.nickname ?? devEui;

  let lastReadingTime: string | null = null;
  let latestMs = Number.NEGATIVE_INFINITY;
  for (const item of items) {
    const ms = Date.parse(item.time);
    if (!Number.isNaN(ms) && ms > latestMs) {
      latestMs = ms;
      lastReadingTime = item.time;
    }
  }

  const chartSeries: SeriesInput[] =
    activeDevEui === ALL_DEVICES
      ? combinedEntries.map((entry) => ({
          key: entry.devEui,
          label: labelFor(entry.devEui),
          data: buildSeries(entry.history.items, activeMetric),
        }))
      : [
          {
            key: activeDevEui,
            label: labelFor(activeDevEui),
            data: buildSeries(items, activeMetric),
          },
        ];
  const hasData = chartSeries.some((entry) => entry.data.length > 0);

  const selectedDevice = devices.find(
    (device) => device.dev_eui === activeDevEui,
  );
  const fields = selectedDevice?.telemetry_fields ?? [];
  const mappedNames = new Set(fields.map((field) => field.field_name));
  const fallbackKeys = metrics.filter((key) => !mappedNames.has(key));
  const hasWidgetData = fields.length > 0 || metrics.length > 0;

  return (
    <div>
      <PageHeader
        title="Dashboard"
        description={appName ?? appId}
        breadcrumbs={
          <Breadcrumbs
            items={[
              { label: 'Dashboard', to: '/dashboard' },
              { label: appName ?? appId },
            ]}
          />
        }
      />

      {devicesLoading && (
        <div className="flex justify-center py-16">
          <Spinner size="lg" />
        </div>
      )}

      {!devicesLoading && devicesError && (
        <Alert variant="error" onRetry={reloadDevices}>
          {devicesError}
        </Alert>
      )}

      {!devicesLoading && !devicesError && devices.length === 0 && (
        <EmptyState
          title="Nenhum device nesta aplicação"
          description="Provisione um device para começar a receber telemetria."
        />
      )}

      {!devicesLoading && !devicesError && devices.length > 0 && (
        <div className="space-y-4">
          <div className="grid gap-4 sm:max-w-xl sm:grid-cols-2">
            <Select
              label="Device"
              name="dev_eui"
              value={activeDevEui}
              onChange={(event) => setSelectedDevEui(event.target.value)}
              options={[
                ...devices.map((device) => ({
                  value: device.dev_eui,
                  label: device.nickname ?? device.dev_eui,
                })),
                { value: ALL_DEVICES, label: 'Todos os devices' },
              ]}
            />
            {activeDevEui === ALL_DEVICES && (
              <Select
                label="Métrica"
                name="metric"
                value={activeMetric}
                disabled={metrics.length === 0}
                onChange={(event) => setMetric(event.target.value)}
                options={metrics.map((key) => ({ value: key, label: key }))}
              />
            )}
          </div>

          {activeDevEui === ALL_DEVICES ? (
            <Card
              title={`Telemetria — ${activeMetric || 'sem métricas'}`}
              action={
                lastReadingTime ? (
                  <span className="text-xs text-muted">
                    Última leitura: {formatDate(lastReadingTime)}
                  </span>
                ) : undefined
              }
            >
              {historyLoading && (
                <div className="flex justify-center py-16">
                  <Spinner size="lg" />
                </div>
              )}

              {!historyLoading && historyError && (
                <Alert variant="error" onRetry={reloadHistory}>
                  {historyError}
                </Alert>
              )}

              {!historyLoading && !historyError && !hasData && (
                <EmptyState
                  title="Sem telemetria"
                  description="Nenhuma leitura disponível para o device selecionado."
                />
              )}

              {!historyLoading && !historyError && hasData && (
                <TelemetryLineChart series={chartSeries} />
              )}
            </Card>
          ) : (
            <Card
              title="Telemetria"
              action={
                lastReadingTime ? (
                  <span className="text-xs text-muted">
                    Última leitura: {formatDate(lastReadingTime)}
                  </span>
                ) : undefined
              }
            >
              {historyLoading && (
                <div className="flex justify-center py-16">
                  <Spinner size="lg" />
                </div>
              )}

              {!historyLoading && historyError && (
                <Alert variant="error" onRetry={reloadHistory}>
                  {historyError}
                </Alert>
              )}

              {!historyLoading && !historyError && !hasWidgetData && (
                <EmptyState
                  title="Sem telemetria"
                  description="Nenhuma leitura disponível para o device selecionado."
                />
              )}

              {!historyLoading && !historyError && hasWidgetData && (
                <div
                  data-testid="dashboard-widgets"
                  className="grid gap-4 sm:grid-cols-2 lg:grid-cols-3"
                >
                  {[...fields]
                    .sort((a, b) => a.sort_order - b.sort_order)
                    .map((field) =>
                      renderFieldWidget(
                        field.field_name,
                        field.label ?? field.field_name,
                        field.unit,
                        field.chart_type,
                        field.min_value,
                        field.max_value,
                        items,
                      ),
                    )}
                  {fallbackKeys.map((key) => {
                    const heuristic = HEURISTIC_FIELDS[key];
                    return renderFieldWidget(
                      key,
                      key,
                      heuristic?.unit ?? null,
                      heuristic?.chart_type ?? 'line',
                      null,
                      null,
                      items,
                    );
                  })}
                </div>
              )}
            </Card>
          )}
        </div>
      )}
    </div>
  );
}
