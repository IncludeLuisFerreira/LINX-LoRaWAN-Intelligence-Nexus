import { PageHeader } from '../../components/layout/PageHeader';
import { Alert } from '../../components/ui/Alert';
import { Card } from '../../components/ui/Card';
import { EmptyState } from '../../components/ui/EmptyState';
import { Spinner } from '../../components/ui/Spinner';
import { Table, type Column } from '../../components/ui/Table';
import { UuidDisplay } from '../../components/ui/UuidDisplay';
import { useAlerts } from '../../hooks/useAlerts';
import type { AlertEvent } from '../../services/alert';
import { formatDate } from '../../utils/format';

const columns: Column<AlertEvent>[] = [
  {
    key: 'alert_id',
    header: 'Alert ID',
    render: (row) => <UuidDisplay value={row.alert_id} />,
  },
  {
    key: 'rule_id',
    header: 'Rule ID',
    render: (row) => <UuidDisplay value={row.rule_id} />,
  },
  {
    key: 'dev_eui',
    header: 'DevEUI',
    render: (row) => <span className="font-mono text-xs">{row.dev_eui}</span>,
  },
  {
    key: 'triggered_at',
    header: 'Disparado em',
    render: (row) => formatDate(row.triggered_at),
  },
  { key: 'message', header: 'Mensagem' },
];

export default function Alerts() {
  const { rows, error, loading, reload } = useAlerts();
  const hasRows = rows.length > 0;

  return (
    <div className="space-y-6">
      <PageHeader
        title="Alertas"
        description="Eventos disparados pelo motor de regras (UC08), do mais recente ao mais antigo."
      />

      <Card title="Alertas disparados">
        {loading && !hasRows && (
          <div className="flex justify-center py-8">
            <Spinner size="lg" />
          </div>
        )}

        {!loading && error && !hasRows && (
          <Alert variant="error" onRetry={reload}>
            {error}
          </Alert>
        )}

        {error && hasRows && (
          <Alert variant="error" onRetry={reload}>
            Dados desatualizados: {error}
          </Alert>
        )}

        {!loading && !error && !hasRows && (
          <EmptyState
            title="Nenhum alerta disparado"
            description="Quando uma regra for violada, o alerta aparecerá aqui."
          />
        )}

        {hasRows && (
          <Table columns={columns} rows={rows} rowKey={(row) => row.alert_id} />
        )}
      </Card>
    </div>
  );
}
