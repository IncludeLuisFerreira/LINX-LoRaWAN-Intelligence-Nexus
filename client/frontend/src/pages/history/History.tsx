import { useMemo, useState } from 'react';
import { PageHeader } from '../../components/layout/PageHeader';
import { Card } from '../../components/ui/Card';
import { Alert } from '../../components/ui/Alert';
import { Spinner } from '../../components/ui/Spinner';
import { EmptyState } from '../../components/ui/EmptyState';
import { Table, type Column } from '../../components/ui/Table';
import { Input } from '../../components/ui/Input';
import { Select } from '../../components/ui/Select';
import { tenantService } from '../../services/tenant';
import { applicationService } from '../../services/app';
import { deviceService } from '../../services/device';
import { useAsyncData } from '../../hooks/useAsyncData';
import {
  fetchHistoryWindow,
  numericMetrics,
  filterItemsByRange,
  telemetryItemKey,
  type TelemetryItem,
} from '../../services/telemetry';
import { resolveDateRange } from '../../utils/dateRange';
import { formatDate } from '../../utils/format';

interface AppScope {
  appId: string;
  label: string;
}

interface DeviceScope {
  appId: string;
  devices: Awaited<ReturnType<typeof deviceService.listByApp>>;
}

interface HistoryRow {
  key: string;
  time: string;
  dev_eui: string;
  metric: string;
  value: string;
}

/**
 * O contrato de devices exige `app_id`; por isso o histórico é escopado por
 * aplicação (tenant → apps → devices), sem depender de uma listagem global que
 * o backend não oferece.
 */
async function loadAppScopes(): Promise<AppScope[]> {
  const tenants = await tenantService.list();
  const perTenant = await Promise.all(
    tenants.map(async (tenant) => {
      const apps = await applicationService.listByTenant(tenant.id);
      return apps.map((app) => ({
        appId: app.id,
        label: `${tenant.name} / ${app.name}`,
      }));
    }),
  );
  return perTenant.flat();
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
    data: scopesData,
    error: scopesError,
    loading: scopesLoading,
  } = useAsyncData(loadAppScopes, []);
  const scopes = scopesData ?? [];

  const [selectedAppId, setSelectedAppId] = useState('');
  const appId =
    selectedAppId && scopes.some((scope) => scope.appId === selectedAppId)
      ? selectedAppId
      : (scopes[0]?.appId ?? '');

  const {
    data: deviceScope,
    error: devicesError,
    loading: devicesLoading,
  } = useAsyncData<DeviceScope>(
    async () => ({
      appId,
      devices: appId ? await deviceService.listByApp(appId) : [],
    }),
    [appId],
  );
  const devices =
    deviceScope && deviceScope.appId === appId ? deviceScope.devices : [];

  const [selectedDevEui, setSelectedDevEui] = useState('');
  const [fromDate, setFromDate] = useState('');
  const [toDate, setToDate] = useState('');
  const [metric, setMetric] = useState('all');

  const devEui =
    selectedDevEui && devices.some((d) => d.dev_eui === selectedDevEui)
      ? selectedDevEui
      : (devices[0]?.dev_eui ?? '');

  const range = useMemo(
    () => resolveDateRange(fromDate, toDate),
    [fromDate, toDate],
  );

  const {
    data: historyData,
    error,
    loading,
  } = useAsyncData(
    () =>
      devEui && !range.error
        ? fetchHistoryWindow(devEui, { from: range.from, to: range.to })
        : Promise.resolve({ items: [] as TelemetryItem[], truncated: false }),
    [devEui, range.from, range.to, range.error],
  );

  const items = useMemo(() => historyData?.items ?? [], [historyData]);

  const filteredByRange = useMemo(
    () => filterItemsByRange(items, range.from, range.to),
    [items, range.from, range.to],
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
    const seen = new Set<string>();
    for (const item of filteredByRange) {
      const itemKey = telemetryItemKey(item);
      const entries = Object.entries(item.payload ?? {});
      for (const [key, value] of entries) {
        if (activeMetric !== 'all' && key !== activeMetric) continue;
        const rowKey = `${itemKey}|${key}`;
        if (seen.has(rowKey)) continue;
        seen.add(rowKey);
        out.push({
          key: rowKey,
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

  const setupLoading = scopesLoading || devicesLoading;
  const setupError = scopesError || devicesError;
  const hasApp = scopes.length > 0;
  const hasDevices = devices.length > 0;
  const canShowResults = !setupLoading && !setupError && hasDevices;
  const truncatedMessage =
    range.from || range.to
      ? 'O período tem mais eventos do que o máximo carregado. Refine o intervalo para ver todos.'
      : 'Exibindo apenas os eventos mais recentes. Informe um período para buscar eventos mais antigos.';

  return (
    <div className="space-y-6">
      <PageHeader
        title="Histórico"
        description="Consulte a telemetria histórica por dispositivo, período e métrica (UC09)."
      />

      <Card title="Filtros">
        <div className="grid gap-4 sm:grid-cols-2 lg:grid-cols-5">
          <Input
            label="De"
            name="from"
            type="date"
            value={fromDate}
            onChange={(e) => setFromDate(e.target.value)}
          />
          <Input
            label="Até"
            name="to"
            type="date"
            value={toDate}
            onChange={(e) => setToDate(e.target.value)}
          />
          <Select
            label="Aplicação"
            name="app_id"
            value={appId}
            disabled={scopesLoading || !hasApp}
            onChange={(e) => {
              setSelectedAppId(e.target.value);
              setSelectedDevEui('');
            }}
            options={
              hasApp
                ? scopes.map((scope) => ({
                    value: scope.appId,
                    label: scope.label,
                  }))
                : [{ value: '', label: 'Nenhuma aplicação' }]
            }
          />
          <Select
            label="Dispositivo"
            name="dev_eui"
            value={devEui}
            disabled={devicesLoading || !hasDevices}
            onChange={(e) => setSelectedDevEui(e.target.value)}
            options={
              hasDevices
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
        {range.error && (
          <div className="mt-4">
            <Alert variant="error">{range.error}</Alert>
          </div>
        )}
      </Card>

      <Card title="Telemetria">
        {setupLoading && (
          <div className="flex justify-center py-8">
            <Spinner size="lg" />
          </div>
        )}

        {!setupLoading && setupError && (
          <Alert variant="error">{setupError}</Alert>
        )}

        {!setupLoading && !setupError && !hasApp && (
          <EmptyState
            title="Nenhuma aplicação encontrada"
            description="Crie uma aplicação com devices para consultar o histórico."
          />
        )}

        {!setupLoading && !setupError && hasApp && !hasDevices && (
          <EmptyState
            title="Nenhum dispositivo encontrado"
            description="Provisione um device na aplicação selecionada para consultar o histórico."
          />
        )}

        {canShowResults && range.error && (
          <EmptyState
            title="Período inválido"
            description="Corrija as datas dos filtros para consultar o histórico."
          />
        )}

        {canShowResults && !range.error && loading && (
          <div className="flex justify-center py-8">
            <Spinner size="lg" />
          </div>
        )}

        {canShowResults && !range.error && !loading && error && (
          <Alert variant="error">{error}</Alert>
        )}

        {canShowResults &&
          !range.error &&
          !loading &&
          !error &&
          historyData?.truncated && (
            <div className="mb-4">
              <Alert variant="info">{truncatedMessage}</Alert>
            </div>
          )}

        {canShowResults &&
          !range.error &&
          !loading &&
          !error &&
          rows.length === 0 && (
            <EmptyState
              title="Sem dados para os filtros"
              description="Ajuste o período, dispositivo ou métrica para ver leituras."
            />
          )}

        {canShowResults &&
          !range.error &&
          !loading &&
          !error &&
          rows.length > 0 && (
            <Table columns={columns} rows={rows} rowKey={(r) => r.key} />
          )}
      </Card>
    </div>
  );
}
