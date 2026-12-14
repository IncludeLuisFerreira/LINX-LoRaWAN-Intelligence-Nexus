import { useState } from 'react';
import {
  boardIntegrationService,
  type BoardIntegration,
} from '../../services/boardIntegration';
import { getErrorMessage } from '../../services/api';
import { useAsyncData } from '../../hooks/useAsyncData';
import { Alert } from '../../components/ui/Alert';
import { Badge } from '../../components/ui/Badge';
import { Button } from '../../components/ui/Button';
import { Card } from '../../components/ui/Card';
import { ConfirmDialog } from '../../components/ui/ConfirmDialog';
import { EmptyState } from '../../components/ui/EmptyState';
import { Spinner } from '../../components/ui/Spinner';
import { Plus, Trash } from '../../components/ui/icons';

interface BoardIntegrationCardProps {
  tenantId: string;
  appId: string;
}

export function BoardIntegrationCard({
  tenantId,
  appId,
}: BoardIntegrationCardProps) {
  const { data, error, loading, reload } = useAsyncData<BoardIntegration | null>(
    async () => {
      const integrations = await boardIntegrationService.list(tenantId, appId);
      return (
        integrations.find((integration) => integration.kind === 'thingsboard') ??
        null
      );
    },
    [tenantId, appId],
  );

  const [busy, setBusy] = useState(false);
  const [actionError, setActionError] = useState('');
  const [success, setSuccess] = useState('');
  const [disabling, setDisabling] = useState(false);
  const [deleting, setDeleting] = useState(false);

  const integration = data ?? null;

  function startAction() {
    setActionError('');
    setSuccess('');
    setBusy(true);
  }

  async function create() {
    startAction();
    try {
      await boardIntegrationService.create(tenantId, appId, {
        kind: 'thingsboard',
      });
      setSuccess('Integração criada.');
      reload();
    } catch (err) {
      setActionError(getErrorMessage(err));
    } finally {
      setBusy(false);
    }
  }

  async function toggleEnabled() {
    if (!integration) return;
    startAction();
    try {
      await boardIntegrationService.patch(tenantId, appId, integration.id, {
        enabled: !integration.enabled,
      });
      setDisabling(false);
      setSuccess(
        integration.enabled
          ? 'Integração desabilitada.'
          : 'Integração habilitada.',
      );
      reload();
    } catch (err) {
      setActionError(getErrorMessage(err));
    } finally {
      setBusy(false);
    }
  }

  async function remove() {
    if (!integration) return;
    startAction();
    try {
      await boardIntegrationService.remove(tenantId, appId, integration.id);
      setDeleting(false);
      setSuccess('Integração excluída.');
      reload();
    } catch (err) {
      setActionError(getErrorMessage(err));
    } finally {
      setBusy(false);
    }
  }

  return (
    <Card
      title="Integração ThingsBoard"
      action={
        integration ? undefined : (
          <Button onClick={() => void create()} loading={busy}>
            <Plus className="h-4 w-4" />
            Conectar ThingsBoard
          </Button>
        )
      }
    >
      <div className="space-y-3">
        {actionError && <Alert variant="error">{actionError}</Alert>}
        {success && <Alert variant="success">{success}</Alert>}
        {error ? (
          <Alert variant="error" onRetry={reload}>
            {error}
          </Alert>
        ) : loading ? (
          <div className="flex justify-center py-8">
            <Spinner />
          </div>
        ) : integration === null ? (
          <EmptyState
            title="Nenhuma integração"
            description="Crie a integração ThingsBoard desta aplicação."
          />
        ) : (
          <>
            <dl className="grid gap-2 text-sm sm:grid-cols-2">
              <div>
                <dt className="text-xs text-slate-500">Tipo</dt>
                <dd className="text-slate-800">{integration.kind}</dd>
              </div>
              <div>
                <dt className="text-xs text-slate-500">Status</dt>
                <dd>
                  <Badge color={integration.enabled ? 'green' : 'gray'}>
                    {integration.enabled ? 'habilitada' : 'desabilitada'}
                  </Badge>
                </dd>
              </div>
            </dl>
            <div className="flex flex-wrap gap-2">
              <Button
                variant="secondary"
                onClick={() =>
                  integration.enabled
                    ? setDisabling(true)
                    : void toggleEnabled()
                }
                loading={busy}
              >
                {integration.enabled ? 'Desabilitar' : 'Habilitar'}
              </Button>
              <Button
                variant="ghost"
                aria-label="Excluir integração"
                onClick={() => setDeleting(true)}
              >
                <Trash className="h-4 w-4 text-red-500" />
              </Button>
            </div>
          </>
        )}
      </div>

      <ConfirmDialog
        open={disabling}
        title="Desabilitar integração"
        message="A integração ThingsBoard desta aplicação será desabilitada. Continuar?"
        confirmLabel="Desabilitar"
        loading={busy}
        onConfirm={toggleEnabled}
        onCancel={() => setDisabling(false)}
      />

      <ConfirmDialog
        open={deleting}
        title="Excluir integração"
        message="A integração ThingsBoard desta aplicação será removida. Continuar?"
        confirmLabel="Excluir"
        loading={busy}
        onConfirm={remove}
        onCancel={() => setDeleting(false)}
      />
    </Card>
  );
}
