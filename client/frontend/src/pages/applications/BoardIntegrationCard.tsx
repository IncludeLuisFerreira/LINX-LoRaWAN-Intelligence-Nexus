import { useState, type FormEvent } from 'react';
import {
  boardIntegrationService,
  type BoardDelivery,
  type BoardIntegration,
  type CreateBoardIntegrationInput,
  type UpdateBoardIntegrationInput,
} from '../../services/boardIntegration';
import { deviceService, type DeviceOutput } from '../../services/device';
import { getErrorMessage } from '../../services/api';
import { useAsyncData } from '../../hooks/useAsyncData';
import { formatDate } from '../../utils/format';
import { Alert } from '../../components/ui/Alert';
import { Badge } from '../../components/ui/Badge';
import { Button } from '../../components/ui/Button';
import { Card } from '../../components/ui/Card';
import { ConfirmDialog } from '../../components/ui/ConfirmDialog';
import { EmptyState } from '../../components/ui/EmptyState';
import { Input } from '../../components/ui/Input';
import { Modal } from '../../components/ui/Modal';
import { Spinner } from '../../components/ui/Spinner';
import { Table, type Column } from '../../components/ui/Table';
import { Plus, Trash } from '../../components/ui/icons';

interface BoardIntegrationCardProps {
  tenantId: string;
  appId: string;
}

interface CardData {
  integration: BoardIntegration | null;
  devices: DeviceOutput[];
}

function isHttpUrl(value: string): boolean {
  try {
    const url = new URL(value);
    return url.protocol === 'http:' || url.protocol === 'https:';
  } catch {
    return false;
  }
}

function deliveryColor(
  status: BoardDelivery['status'],
): 'green' | 'gray' | 'red' | 'blue' {
  if (status === 'success') return 'green';
  if (status === 'dead') return 'red';
  if (status === 'failed') return 'blue';
  return 'gray';
}

interface FormModalProps {
  integration: BoardIntegration | null;
  devices: DeviceOutput[];
  busy: boolean;
  error: string;
  onClose: () => void;
  onCreate: (values: CreateBoardIntegrationInput) => void;
  onUpdate: (values: UpdateBoardIntegrationInput) => void;
}

function IntegrationFormModal({
  integration,
  devices,
  busy,
  error,
  onClose,
  onCreate,
  onUpdate,
}: FormModalProps) {
  const [baseUrl, setBaseUrl] = useState(integration?.config.base_url ?? '');
  const [tokens, setTokens] = useState<Record<string, string>>({});
  const [removals, setRemovals] = useState<string[]>([]);
  const [validation, setValidation] = useState('');

  const mapped = new Set(integration?.device_euis ?? []);
  const removed = new Set(removals);

  function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    const url = baseUrl.trim();
    if (!isHttpUrl(url)) {
      setValidation('Informe uma URL HTTP(S) válida e alcançável pelo LINX.');
      return;
    }
    const filled = Object.fromEntries(
      Object.entries(tokens).filter(([, value]) => value.trim()),
    );
    if (integration === null && Object.keys(filled).length === 0) {
      setValidation('Informe o token de ao menos um device.');
      return;
    }
    setValidation('');

    if (integration === null) {
      onCreate({
        kind: 'thingsboard',
        config: { base_url: url, mode: 'device_token' },
        credentials: { device_tokens: filled },
        enabled: true,
      });
      return;
    }

    const update: UpdateBoardIntegrationInput = {
      config: {
        ...integration.config,
        base_url: url,
        mode: integration.config.mode ?? 'device_token',
      },
    };
    if (Object.keys(filled).length > 0) {
      update.credentials = { device_tokens: filled };
    }
    if (removals.length > 0) {
      update.remove_device_euis = removals;
    }
    onUpdate(update);
  }

  return (
    <Modal
      open
      onClose={onClose}
      title={integration ? 'Editar integração ThingsBoard' : 'Conectar ThingsBoard'}
      footer={
        <>
          <Button variant="secondary" onClick={onClose} disabled={busy}>
            Cancelar
          </Button>
          <Button type="submit" form="board-integration-form" loading={busy}>
            Salvar integração
          </Button>
        </>
      }
    >
      <form
        id="board-integration-form"
        className="space-y-4"
        onSubmit={submit}
      >
        {(validation || error) && (
          <Alert variant="error">{validation || error}</Alert>
        )}
        <Input
          label="URL do ThingsBoard"
          name="base_url"
          type="url"
          placeholder="https://thingsboard.exemplo.com"
          value={baseUrl}
          onChange={(event) => setBaseUrl(event.target.value)}
          disabled={busy}
        />
        <Alert variant="info">
          Use a URL vista pelo LINX (dentro do Docker, ex.:{' '}
          <code>http://tb-demo:9090</code>). O token é o access token do device
          no ThingsBoard (Manage credentials) e não é exibido depois de salvo.
        </Alert>

        {devices.length === 0 ? (
          <Alert variant="info">
            Nenhum device cadastrado nesta aplicação. Cadastre o sensor antes
            de configurar o ThingsBoard.
          </Alert>
        ) : (
          <div className="space-y-3">
            {devices.map((device) => {
              const isMapped = mapped.has(device.dev_eui);
              const isRemoved = removed.has(device.dev_eui);
              if (isMapped && isRemoved) {
                return (
                  <div
                    key={device.dev_eui}
                    className="flex items-center justify-between rounded-lg bg-slate-50 px-3 py-2 text-sm"
                  >
                    <span>
                      {device.dev_eui} — token será removido ao salvar
                    </span>
                    <Button
                      type="button"
                      variant="ghost"
                      className="px-2 py-1 text-xs"
                      onClick={() =>
                        setRemovals((current) =>
                          current.filter((eui) => eui !== device.dev_eui),
                        )
                      }
                    >
                      Cancelar remoção
                    </Button>
                  </div>
                );
              }
              return (
                <div key={device.dev_eui} className="space-y-1">
                  <div className="flex items-center justify-between">
                    <span className="text-xs text-slate-500">
                      {device.dev_eui}
                      {device.nickname ? ` · ${device.nickname}` : ''}
                    </span>
                    {isMapped && (
                      <span className="flex items-center gap-2">
                        <Badge color="green">token configurado</Badge>
                        <Button
                          type="button"
                          variant="ghost"
                          className="px-2 py-1 text-xs"
                          aria-label={`Remover token ${device.dev_eui}`}
                          onClick={() =>
                            setRemovals((current) => [
                              ...current,
                              device.dev_eui,
                            ])
                          }
                        >
                          Remover token
                        </Button>
                      </span>
                    )}
                  </div>
                  <Input
                    label={
                      isMapped
                        ? `Novo token para ${device.dev_eui}`
                        : `Token do device ${device.dev_eui}`
                    }
                    name={`token_${device.dev_eui}`}
                    type="password"
                    autoComplete="new-password"
                    placeholder={
                      isMapped ? 'Deixe em branco para manter' : 'access token'
                    }
                    value={tokens[device.dev_eui] ?? ''}
                    onChange={(event) =>
                      setTokens((current) => ({
                        ...current,
                        [device.dev_eui]: event.target.value,
                      }))
                    }
                    disabled={busy}
                  />
                </div>
              );
            })}
          </div>
        )}
      </form>
    </Modal>
  );
}

interface DeliveriesModalProps {
  tenantId: string;
  appId: string;
  integration: BoardIntegration;
  onClose: () => void;
}

function DeliveriesModal({
  tenantId,
  appId,
  integration,
  onClose,
}: DeliveriesModalProps) {
  const { data, error, loading, reload } = useAsyncData(
    () => boardIntegrationService.listDeliveries(tenantId, appId, integration.id),
    [tenantId, appId, integration.id],
  );
  const deliveries = data ?? [];

  const columns: Column<BoardDelivery>[] = [
    {
      key: 'status',
      header: 'Status',
      render: (delivery) => (
        <Badge color={deliveryColor(delivery.status)}>
          {delivery.status}
        </Badge>
      ),
    },
    {
      key: 'attempts',
      header: 'Tentativas',
      render: (delivery) => String(delivery.attempts),
    },
    {
      key: 'http',
      header: 'HTTP',
      render: (delivery) =>
        delivery.last_status_code === null
          ? '—'
          : String(delivery.last_status_code),
    },
    {
      key: 'error',
      header: 'Erro',
      render: (delivery) => (
        <span className="font-mono text-xs text-slate-600">
          {delivery.last_error ?? '—'}
        </span>
      ),
    },
    {
      key: 'created_at',
      header: 'Quando',
      render: (delivery) => formatDate(delivery.created_at),
    },
  ];

  return (
    <Modal
      open
      onClose={onClose}
      title="Entregas para o ThingsBoard"
      footer={<Button onClick={onClose}>Fechar</Button>}
    >
      <div className="space-y-3">
        <div className="flex justify-end">
          <Button variant="secondary" onClick={reload} disabled={loading}>
            Atualizar
          </Button>
        </div>
        {error ? (
          <Alert variant="error" onRetry={reload}>
            {error}
          </Alert>
        ) : loading ? (
          <div className="flex justify-center py-6">
            <Spinner />
          </div>
        ) : deliveries.length === 0 ? (
          <EmptyState
            title="Nenhuma entrega ainda"
            description="Publique telemetria do sensor para ver as entregas aqui."
          />
        ) : (
          <Table
            columns={columns}
            rows={deliveries}
            rowKey={(delivery) => String(delivery.id)}
          />
        )}
      </div>
    </Modal>
  );
}

export function BoardIntegrationCard({
  tenantId,
  appId,
}: BoardIntegrationCardProps) {
  const { data, error, loading, reload } = useAsyncData<CardData>(
    async () => {
      const [integrations, devices] = await Promise.all([
        boardIntegrationService.list(tenantId, appId),
        deviceService.listByApp(appId),
      ]);
      return {
        integration:
          integrations.find(
            (integration) => integration.kind === 'thingsboard',
          ) ?? null,
        devices,
      };
    },
    [tenantId, appId],
  );

  const [formOpen, setFormOpen] = useState(false);
  const [deliveriesOpen, setDeliveriesOpen] = useState(false);
  const [busy, setBusy] = useState(false);
  const [actionError, setActionError] = useState('');
  const [success, setSuccess] = useState('');
  const [disabling, setDisabling] = useState(false);
  const [deleting, setDeleting] = useState(false);

  const integration = data?.integration ?? null;
  const devices = data?.devices ?? [];

  function startAction() {
    setActionError('');
    setSuccess('');
    setBusy(true);
  }

  async function create(values: CreateBoardIntegrationInput) {
    startAction();
    try {
      await boardIntegrationService.create(tenantId, appId, values);
      setFormOpen(false);
      setSuccess('Integração criada. A telemetria começará a ser enviada.');
      reload();
    } catch (err) {
      setActionError(getErrorMessage(err));
    } finally {
      setBusy(false);
    }
  }

  async function update(values: UpdateBoardIntegrationInput) {
    if (!integration) return;
    startAction();
    try {
      await boardIntegrationService.patch(
        tenantId,
        appId,
        integration.id,
        values,
      );
      setFormOpen(false);
      setSuccess('Integração atualizada.');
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
        integration ? (
          <Button onClick={() => setFormOpen(true)}>
            <Plus className="h-4 w-4" />
            Editar integração
          </Button>
        ) : (
          <Button onClick={() => setFormOpen(true)}>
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
            description={
              'Para enviar a telemetria ao ThingsBoard: 1) crie um device no ' +
              'ThingsBoard com o mesmo nome do dev_eui; 2) copie o access ' +
              'token do device; 3) clique em "Conectar ThingsBoard".'
            }
          />
        ) : (
          <>
            <dl className="grid gap-2 text-sm sm:grid-cols-2">
              <div>
                <dt className="text-xs text-slate-500">URL</dt>
                <dd className="font-mono text-xs text-slate-800">
                  {integration.config.base_url}
                </dd>
              </div>
              <div>
                <dt className="text-xs text-slate-500">Status</dt>
                <dd>
                  <Badge color={integration.enabled ? 'green' : 'gray'}>
                    {integration.enabled ? 'habilitada' : 'desabilitada'}
                  </Badge>
                </dd>
              </div>
              <div>
                <dt className="text-xs text-slate-500">Devices com token</dt>
                <dd className="text-slate-800">
                  {integration.device_euis.length === 0
                    ? 'nenhum'
                    : integration.device_euis.join(', ')}
                </dd>
              </div>
            </dl>
            <div className="flex flex-wrap gap-2">
              <Button variant="secondary" onClick={() => setDeliveriesOpen(true)}>
                Entregas
              </Button>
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

      {formOpen && (
        <IntegrationFormModal
          integration={integration}
          devices={devices}
          busy={busy}
          error={actionError}
          onClose={() => {
            setFormOpen(false);
            setActionError('');
          }}
          onCreate={create}
          onUpdate={update}
        />
      )}

      {deliveriesOpen && integration && (
        <DeliveriesModal
          tenantId={tenantId}
          appId={appId}
          integration={integration}
          onClose={() => setDeliveriesOpen(false)}
        />
      )}

      <ConfirmDialog
        open={disabling}
        title="Desabilitar integração"
        message="Novas telemetrias deixarão de ser enviadas ao ThingsBoard (efeito em até 30s). Continuar?"
        confirmLabel="Desabilitar"
        loading={busy}
        onConfirm={toggleEnabled}
        onCancel={() => setDisabling(false)}
      />

      <ConfirmDialog
        open={deleting}
        title="Excluir integração"
        message="A integração e o histórico de entregas serão removidos. Continuar?"
        confirmLabel="Excluir"
        loading={busy}
        onConfirm={remove}
        onCancel={() => setDeleting(false)}
      />
    </Card>
  );
}
