import { useCallback, useEffect, useState } from 'react';
import { PageHeader } from '../../components/layout/PageHeader';
import { Card } from '../../components/ui/Card';
import { Alert } from '../../components/ui/Alert';
import { Spinner } from '../../components/ui/Spinner';
import { EmptyState } from '../../components/ui/EmptyState';
import { Table, type Column } from '../../components/ui/Table';
import { getErrorMessage } from '../../services/api';
import { alertService, type AlertEvent } from '../../services/alert';
import { formatDate } from '../../utils/format';

const columns: Column<AlertEvent>[] = [
  { key: 'alert_id', header: 'Alert ID' },
  { key: 'rule_id', header: 'Rule ID' },
  { key: 'dev_eui', header: 'DevEUI' },
  {
    key: 'triggered_at',
    header: 'Disparado em',
    render: (row) => formatDate(row.triggered_at),
  },
  { key: 'message', header: 'Mensagem' },
];

export default function Alerts() {
  const [rows, setRows] = useState<AlertEvent[]>([]);
  const [error, setError] = useState('');
  const [loading, setLoading] = useState(true);

  const refresh = useCallback(async () => {
    try {
      const items = await alertService.list();
      setRows(items);
      setError('');
    } catch (err) {
      setError(getErrorMessage(err));
    } finally {
      setLoading(false);
    }
  }, []);

  useEffect(() => {
    let active = true;
    alertService
      .list()
      .then((items) => {
        if (active) {
          setRows(items);
          setError('');
        }
      })
      .catch((err) => {
        if (active) setError(getErrorMessage(err));
      })
      .finally(() => {
        if (active) setLoading(false);
      });

    // Atualiza ao chegar novo alerta (polling leve; substituível por push futuro).
    const id = window.setInterval(() => {
      void alertService
        .list()
        .then((items) => {
          if (active) setRows(items);
        })
        .catch(() => {
          // Mantém a última lista válida; erro persistente aparece no fetch inicial/retry.
        });
    }, 10000);
    return () => {
      active = false;
      window.clearInterval(id);
    };
  }, []);

  function handleRetry() {
    setLoading(true);
    setError('');
    void refresh();
  }

  return (
    <div className="space-y-6">
      <PageHeader
        title="Alertas"
        description="Eventos disparados pelo motor de regras (UC08), do mais recente ao mais antigo."
      />

      <Card title="Alertas disparados">
        {loading && rows.length === 0 && (
          <div className="flex justify-center py-8">
            <Spinner size="lg" />
          </div>
        )}

        {!loading && error && rows.length === 0 && (
          <Alert variant="error" onRetry={handleRetry}>
            {error}
          </Alert>
        )}

        {!loading && !error && rows.length === 0 && (
          <EmptyState
            title="Nenhum alerta disparado"
            description="Quando uma regra for violada, o alerta aparecerá aqui."
          />
        )}

        {rows.length > 0 && (
          <Table columns={columns} rows={rows} rowKey={(row) => row.alert_id} />
        )}
      </Card>
    </div>
  );
}
