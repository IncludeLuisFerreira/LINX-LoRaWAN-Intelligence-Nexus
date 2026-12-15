import { useEffect, useRef, useState } from 'react';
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
import { Modal } from '../../components/ui/Modal';
import { Spinner } from '../../components/ui/Spinner';
import { Plus, Trash } from '../../components/ui/icons';

const DEFAULT_ENDPOINT_PATH = '/ext/telemetry';

interface BoardIntegrationCardProps {
  tenantId: string;
  appId: string;
}

interface RevealedToken {
  token: string;
  endpointPath: string;
  title: string;
}

interface CopyButtonProps {
  value: string;
  label: string;
  ariaLabel: string;
}

function CopyButton({ value, label, ariaLabel }: CopyButtonProps) {
  const [status, setStatus] = useState<'idle' | 'copied' | 'error'>('idle');
  const timeoutRef = useRef<number | undefined>(undefined);

  useEffect(
    () => () => {
      if (timeoutRef.current !== undefined) {
        window.clearTimeout(timeoutRef.current);
      }
    },
    [],
  );

  function scheduleReset() {
    timeoutRef.current = window.setTimeout(() => setStatus('idle'), 1500);
  }

  async function copy() {
    if (timeoutRef.current !== undefined) {
      window.clearTimeout(timeoutRef.current);
    }
    if (!navigator.clipboard?.writeText) {
      setStatus('error');
      scheduleReset();
      return;
    }
    try {
      await navigator.clipboard.writeText(value);
      setStatus('copied');
    } catch {
      setStatus('error');
    }
    scheduleReset();
  }

  return (
    <Button
      type="button"
      variant="secondary"
      onClick={copy}
      aria-label={ariaLabel}
    >
      {status === 'copied'
        ? 'Copiado!'
        : status === 'error'
          ? 'Falha ao copiar'
          : label}
    </Button>
  );
}

export function BoardIntegrationCard({
  tenantId,
  appId,
}: BoardIntegrationCardProps) {
  const { data, error, loading, reload } =
    useAsyncData<BoardIntegration | null>(async () => {
      const integrations = await boardIntegrationService.list(tenantId, appId);
      return (
        integrations.find(
          (integration) => integration.kind === 'thingsboard',
        ) ?? null
      );
    }, [tenantId, appId]);

  const [busy, setBusy] = useState(false);
  const [actionError, setActionError] = useState('');
  const [success, setSuccess] = useState('');
  const [endpointPath, setEndpointPath] = useState(DEFAULT_ENDPOINT_PATH);
  const [revealed, setRevealed] = useState<RevealedToken | null>(null);
  const [rotating, setRotating] = useState(false);
  const [disabling, setDisabling] = useState(false);
  const [deleting, setDeleting] = useState(false);

  const integration = data ?? null;
  const endpointUrl = `${window.location.origin}${endpointPath}`;

  function startAction() {
    setActionError('');
    setSuccess('');
    setBusy(true);
  }

  async function create() {
    startAction();
    try {
      const created = await boardIntegrationService.create(tenantId, appId, {
        kind: 'thingsboard',
      });
      setEndpointPath(created.endpoint_path || DEFAULT_ENDPOINT_PATH);
      setRevealed({
        token: created.token,
        endpointPath: created.endpoint_path || DEFAULT_ENDPOINT_PATH,
        title: 'Endpoint de leitura gerado',
      });
      setSuccess('Endpoint gerado.');
      reload();
    } catch (err) {
      setActionError(getErrorMessage(err));
    } finally {
      setBusy(false);
    }
  }

  async function issueToken(title: string, successMessage: string) {
    if (!integration) return;
    startAction();
    try {
      const result = await boardIntegrationService.rotateToken(
        tenantId,
        appId,
        integration.id,
      );
      setEndpointPath(result.endpoint_path || DEFAULT_ENDPOINT_PATH);
      setRevealed({
        token: result.token,
        endpointPath: result.endpoint_path || DEFAULT_ENDPOINT_PATH,
        title,
      });
      setRotating(false);
      setSuccess(successMessage);
      reload();
    } catch (err) {
      setActionError(getErrorMessage(err));
    } finally {
      setBusy(false);
    }
  }

  async function rotate() {
    await issueToken(
      'Credencial rotacionada',
      'Credencial rotacionada. O token anterior foi revogado.',
    );
  }

  async function generateForShell() {
    await issueToken('Endpoint de leitura gerado', 'Endpoint gerado.');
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
      setRevealed(null);
      setSuccess('Integração excluída.');
      reload();
    } catch (err) {
      setActionError(getErrorMessage(err));
    } finally {
      setBusy(false);
    }
  }

  return (
    <>
      <Card title="Integração ThingsBoard">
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
              title="Nenhum endpoint gerado"
              description="Gere o endpoint de leitura de telemetria desta aplicação para o ThingsBoard."
              action={
                <Button onClick={() => void create()} loading={busy}>
                  <Plus className="h-4 w-4" />
                  Gerar endpoint
                </Button>
              }
            />
          ) : (
            <>
              <dl className="grid gap-3 text-sm sm:grid-cols-2">
                <div>
                  <dt className="text-xs text-slate-500">Status</dt>
                  <dd>
                    <Badge color={integration.enabled ? 'green' : 'gray'}>
                      {integration.enabled ? 'habilitada' : 'desabilitada'}
                    </Badge>
                  </dd>
                </div>
                <div>
                  <dt className="text-xs text-slate-500">Credencial</dt>
                  <dd>
                    {integration.token_prefix ? (
                      <code className="rounded bg-slate-100 px-1.5 py-0.5 font-mono text-xs text-slate-800">
                        {integration.token_prefix}
                      </code>
                    ) : (
                      <span className="text-slate-500">
                        Nenhuma credencial gerada
                      </span>
                    )}
                  </dd>
                </div>
                <div className="sm:col-span-2">
                  <dt className="text-xs text-slate-500">
                    Endpoint de leitura
                  </dt>
                  <dd className="mt-1 flex flex-wrap items-center gap-2">
                    <code className="break-all rounded-lg bg-slate-100 px-2 py-1 font-mono text-xs text-slate-800">
                      {endpointUrl}
                    </code>
                    <CopyButton
                      value={endpointUrl}
                      label="Copiar URL"
                      ariaLabel="Copiar URL do endpoint"
                    />
                  </dd>
                </div>
              </dl>
              <div className="flex flex-wrap gap-2">
                {integration.token_prefix ? (
                  <Button
                    variant="secondary"
                    onClick={() => {
                      setActionError('');
                      setRotating(true);
                    }}
                  >
                    Rotacionar
                  </Button>
                ) : (
                  <Button
                    variant="secondary"
                    onClick={() => void generateForShell()}
                    loading={busy}
                  >
                    Gerar endpoint
                  </Button>
                )}
                <Button
                  variant="secondary"
                  onClick={() => {
                    if (integration.enabled) {
                      setActionError('');
                      setDisabling(true);
                    } else {
                      void toggleEnabled();
                    }
                  }}
                  loading={busy}
                >
                  {integration.enabled ? 'Desabilitar' : 'Habilitar'}
                </Button>
                <Button
                  variant="ghost"
                  aria-label="Excluir integração"
                  onClick={() => {
                    setActionError('');
                    setDeleting(true);
                  }}
                >
                  <Trash className="h-4 w-4 text-red-500" />
                </Button>
              </div>
            </>
          )}
        </div>

        <ConfirmDialog
          open={rotating}
          title="Rotacionar credencial"
          message="A credencial atual será revogada imediatamente e um novo token será exibido uma única vez. Continuar?"
          confirmLabel="Rotacionar"
          loading={busy}
          error={actionError}
          onConfirm={() => void rotate()}
          onCancel={() => setRotating(false)}
        />

        <ConfirmDialog
          open={disabling}
          title="Desabilitar integração"
          message="O endpoint de leitura desta aplicação deixará de responder. Continuar?"
          confirmLabel="Desabilitar"
          loading={busy}
          error={actionError}
          onConfirm={() => void toggleEnabled()}
          onCancel={() => setDisabling(false)}
        />

        <ConfirmDialog
          open={deleting}
          title="Excluir integração"
          message="O endpoint e a credencial de leitura desta aplicação serão removidos. Continuar?"
          confirmLabel="Excluir"
          loading={busy}
          error={actionError}
          onConfirm={() => void remove()}
          onCancel={() => setDeleting(false)}
        />
      </Card>

      {revealed && (
        <Modal
          open
          onClose={() => setRevealed(null)}
          title={revealed.title}
          footer={<Button onClick={() => setRevealed(null)}>Concluir</Button>}
        >
          <div className="space-y-3">
            <Alert variant="info">
              Copie o token agora. Ele não será exibido novamente.
            </Alert>
            <div>
              <p className="text-xs text-slate-500">URL do endpoint</p>
              <code className="mt-1 block break-all rounded-lg bg-slate-100 px-3 py-2 font-mono text-xs text-slate-800">
                {`${window.location.origin}${revealed.endpointPath}`}
              </code>
              <div className="mt-2">
                <CopyButton
                  value={`${window.location.origin}${revealed.endpointPath}`}
                  label="Copiar URL"
                  ariaLabel="Copiar URL do endpoint gerado"
                />
              </div>
            </div>
            <div>
              <p className="text-xs text-slate-500">Token</p>
              <code className="mt-1 block break-all rounded-lg bg-slate-100 px-3 py-2 font-mono text-xs text-slate-800">
                {revealed.token}
              </code>
              <div className="mt-2">
                <CopyButton
                  value={revealed.token}
                  label="Copiar token"
                  ariaLabel="Copiar token do endpoint"
                />
              </div>
            </div>
          </div>
        </Modal>
      )}
    </>
  );
}
