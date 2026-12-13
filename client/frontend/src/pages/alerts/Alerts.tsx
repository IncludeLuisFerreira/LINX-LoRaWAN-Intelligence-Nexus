import { useCallback, useEffect, useState } from 'react';
import { PageHeader } from '../../components/layout/PageHeader';
import { Alert } from '../../components/ui/Alert';
import { Button } from '../../components/ui/Button';
import { Card } from '../../components/ui/Card';
import { EmptyState } from '../../components/ui/EmptyState';
import { Spinner } from '../../components/ui/Spinner';
import { Table, type Column } from '../../components/ui/Table';
import { UuidDisplay } from '../../components/ui/UuidDisplay';
import { AlertTriangle } from '../../components/ui/icons';
import { useAlerts } from '../../hooks/useAlerts';
import type { AlertEvent } from '../../services/alert';
import { formatDate } from '../../utils/format';

const READ_STORAGE_KEY = 'linx:alerts:read';

function loadReadIds(): Set<string> {
  try {
    const raw = localStorage.getItem(READ_STORAGE_KEY);
    const parsed = raw ? JSON.parse(raw) : [];
    return new Set(Array.isArray(parsed) ? parsed.map(String) : []);
  } catch {
    return new Set();
  }
}

function persistReadIds(ids: Set<string>): void {
  try {
    localStorage.setItem(READ_STORAGE_KEY, JSON.stringify([...ids]));
  } catch {
    // localStorage indisponível (modo privado): mantém apenas em memória.
  }
}

export default function Alerts() {
  const { rows, error, loading, reload } = useAlerts();
  const hasRows = rows.length > 0;
  const [readIds, setReadIds] = useState<Set<string>>(loadReadIds);

  useEffect(() => {
    persistReadIds(readIds);
  }, [readIds]);

  const markRead = useCallback((alertId: string) => {
    setReadIds((previous) => {
      if (previous.has(alertId)) return previous;
      const next = new Set(previous);
      next.add(alertId);
      return next;
    });
  }, []);

  const markAllRead = useCallback(() => {
    setReadIds((previous) => {
      const next = new Set(previous);
      for (const row of rows) next.add(row.alert_id);
      return next;
    });
  }, [rows]);

  const isUnread = (row: AlertEvent) => !readIds.has(row.alert_id);

  const columns: Column<AlertEvent>[] = [
    {
      key: 'status',
      header: '',
      className: 'w-10',
      render: (row) => {
        const unread = isUnread(row);
        return (
          <span
            role="img"
            aria-label={unread ? 'Alerta não lido' : 'Alerta lido'}
            title={unread ? 'Não lido' : 'Lido'}
          >
            <AlertTriangle
              className={
                unread ? 'h-5 w-5 text-yellow-500' : 'h-5 w-5 text-slate-400'
              }
            />
          </span>
        );
      },
    },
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

  return (
    <div className="space-y-6">
      <PageHeader
        title="Alertas"
        description="Eventos disparados pelo motor de regras (UC08), do mais recente ao mais antigo."
      />

      <Card
        title="Alertas disparados"
        action={
          hasRows ? (
            <Button variant="secondary" onClick={markAllRead}>
              Marcar todos como lidos
            </Button>
          ) : undefined
        }
      >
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
          <Table
            columns={columns}
            rows={rows}
            rowKey={(row) => row.alert_id}
            rowClassName={(row) =>
              isUnread(row)
                ? 'bg-yellow-50 hover:bg-yellow-100'
                : 'bg-slate-50 text-slate-500'
            }
            onRowClick={(row) => markRead(row.alert_id)}
          />
        )}
      </Card>
    </div>
  );
}
