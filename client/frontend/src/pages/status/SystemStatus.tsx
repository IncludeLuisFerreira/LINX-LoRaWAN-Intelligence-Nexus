import { PageHeader } from '../../components/layout/PageHeader';
import { Badge } from '../../components/ui/Badge';
import { Button } from '../../components/ui/Button';
import { Card } from '../../components/ui/Card';
import { Spinner } from '../../components/ui/Spinner';
import { useSystemStatus } from '../../hooks/useSystemStatus';
import type { HealthStatus, ServiceHealth } from '../../services/health';
import { cn } from '../../utils/cn';

type BadgeColor = 'green' | 'red' | 'gray';

const STATUS_META: Record<
  HealthStatus,
  { label: string; color: BadgeColor; dot: string }
> = {
  up: { label: 'Online', color: 'green', dot: 'bg-green-500' },
  down: { label: 'Offline', color: 'red', dot: 'bg-red-500' },
  unknown: {
    label: 'Não configurado',
    color: 'gray',
    dot: 'bg-slate-300',
  },
};

function ServiceStatusCard({ service }: { service: ServiceHealth }) {
  const meta = STATUS_META[service.status];

  return (
    <Card title={service.name}>
      <div className="space-y-3">
        <div className="flex items-center gap-2">
          <span
            className={cn('h-2.5 w-2.5 rounded-full', meta.dot)}
            aria-hidden="true"
          />
          <Badge color={meta.color}>{meta.label}</Badge>
        </div>

        <dl className="space-y-1 text-sm">
          <div className="flex items-center justify-between gap-3">
            <dt className="text-muted">URL</dt>
            <dd
              className="max-w-[65%] truncate font-mono text-xs text-slate-700"
              title={service.url || '—'}
            >
              {service.url || '—'}
            </dd>
          </div>
          <div className="flex items-center justify-between gap-3">
            <dt className="text-muted">Latência</dt>
            <dd className="text-slate-700">
              {service.latencyMs === null ? '—' : `${service.latencyMs} ms`}
            </dd>
          </div>
          <div className="flex items-center justify-between gap-3">
            <dt className="text-muted">HTTP</dt>
            <dd className="text-slate-700">{service.httpStatus ?? '—'}</dd>
          </div>
        </dl>

        {service.detail && (
          <p className="text-xs text-red-600">{service.detail}</p>
        )}
      </div>
    </Card>
  );
}

function formatUpdatedAt(timestamp: number): string {
  return new Date(timestamp).toLocaleString('pt-BR');
}

export default function SystemStatus() {
  const {
    services,
    loading,
    lastUpdated,
    autoRefresh,
    refresh,
    setAutoRefresh,
  } = useSystemStatus();

  const upCount = services.filter((service) => service.status === 'up').length;
  const configuredCount = services.filter(
    (service) => service.status !== 'unknown',
  ).length;

  return (
    <div className="space-y-6">
      <PageHeader
        title="Status do Sistema"
        description="Saúde dos serviços da plataforma consultada em GET /health, com atualização automática."
        actions={
          <Button onClick={refresh} loading={loading}>
            Atualizar agora
          </Button>
        }
      />

      <div className="flex flex-wrap items-center justify-between gap-3">
        <label className="flex items-center gap-2 text-sm text-slate-600">
          <input
            type="checkbox"
            className="h-4 w-4 rounded border-slate-300 accent-primary-600"
            checked={autoRefresh}
            onChange={(event) => setAutoRefresh(event.target.checked)}
          />
          Atualização automática (30s)
        </label>

        <p className="text-sm text-muted" role="status" aria-live="polite">
          {configuredCount > 0
            ? `${upCount} de ${configuredCount} serviços online`
            : 'Nenhum serviço configurado'}
          {lastUpdated !== null
            ? ` · Última atualização: ${formatUpdatedAt(lastUpdated)}`
            : ' · Aguardando primeira verificação…'}
        </p>
      </div>

      <div className="grid gap-4 sm:grid-cols-2 lg:grid-cols-3">
        {services.map((service) => (
          <ServiceStatusCard key={service.id} service={service} />
        ))}
      </div>

      {loading && (
        <div className="flex justify-center">
          <Spinner size="sm" />
        </div>
      )}
    </div>
  );
}
