import { useEffect, useRef, useState, type FormEvent } from 'react';
import {
  networkConnectionService,
  NETWORK_PROVIDER_TYPES,
  type CreateNetworkConnectionInput,
  type NetworkConnection,
  type NetworkConnectionWithToken,
  type NetworkProviderType,
} from '../../services/networkConnection';
import { getErrorMessage } from '../../services/api';
import { useAsyncData } from '../../hooks/useAsyncData';
import { formatDate } from '../../utils/format';
import { Badge } from '../../components/ui/Badge';
import { Button } from '../../components/ui/Button';
import { Card } from '../../components/ui/Card';
import { Table, type Column } from '../../components/ui/Table';
import { Alert } from '../../components/ui/Alert';
import { Spinner } from '../../components/ui/Spinner';
import { EmptyState } from '../../components/ui/EmptyState';
import { ConfirmDialog } from '../../components/ui/ConfirmDialog';
import { Input } from '../../components/ui/Input';
import { Modal } from '../../components/ui/Modal';
import { Plus, Trash } from '../../components/ui/icons';

interface NetworkConnectionsCardProps {
  tenantId: string;
  appId: string;
}

const CONFIG_PROVIDERS: NetworkProviderType[] = ['ttn', 'everynet'];

function configSummary(connection: NetworkConnection): string {
  const entries = Object.entries(connection.config ?? {});
  if (entries.length === 0) return '—';
  return entries
    .map(([key, value]) => `${key}: ${String(value)}`)
    .join(' · ');
}

interface ConnectionFormModalProps {
  open: boolean;
  busy: boolean;
  error: string;
  onClose: () => void;
  onSubmit: (values: CreateNetworkConnectionInput) => void;
}

function ConnectionFormModal({
  open,
  busy,
  error,
  onClose,
  onSubmit,
}: ConnectionFormModalProps) {
  const [name, setName] = useState('');
  const [provider, setProvider] =
    useState<NetworkProviderType>('chirpstack');
  const [baseUrl, setBaseUrl] = useState('');
  const [apiKey, setApiKey] = useState('');
  const [applicationId, setApplicationId] = useState('');
  const [frequencyPlanId, setFrequencyPlanId] = useState(
    'AU_915_928_FSB_2',
  );
  const [lorawanVersion, setLorawanVersion] = useState('1.0.3');
  const [lorawanPhyVersion, setLorawanPhyVersion] = useState('1.0.3-a');
  const [isDefault, setIsDefault] = useState(true);
  const [validation, setValidation] = useState('');

  const needsConfig = CONFIG_PROVIDERS.includes(provider);

  function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    const trimmed = name.trim();
    if (!trimmed) {
      setValidation('Informe um nome para a conexão.');
      return;
    }

    const config: Record<string, unknown> = {};
    if (needsConfig) {
      if (!baseUrl.trim() || !apiKey.trim() || !applicationId.trim()) {
        setValidation('Preencha URL base, API key e application ID.');
        return;
      }
      config.base_url = baseUrl.trim();
      config.api_key = apiKey.trim();
      config.application_id = applicationId.trim();
      if (provider === 'ttn') {
        config.frequency_plan_id = frequencyPlanId.trim();
        config.lorawan_version = lorawanVersion.trim();
        config.lorawan_phy_version = lorawanPhyVersion.trim();
      }
    }

    setValidation('');
    onSubmit({
      name: trimmed,
      provider_type: provider,
      config,
      is_default: isDefault,
    });
  }

  return (
    <Modal
      open={open}
      onClose={onClose}
      title="Nova conexão"
      footer={
        <>
          <Button variant="secondary" onClick={onClose} disabled={busy}>
            Cancelar
          </Button>
          <Button
            type="submit"
            form="network-connection-form"
            loading={busy}
          >
            Criar conexão
          </Button>
        </>
      }
    >
      <form
        id="network-connection-form"
        className="space-y-4"
        onSubmit={submit}
      >
        {(validation || error) && (
          <Alert variant="error">{validation || error}</Alert>
        )}
        <Input
          label="Nome"
          name="name"
          placeholder="Ex: TTN Europa"
          value={name}
          onChange={(event) => setName(event.target.value)}
          disabled={busy}
        />
        <label className="block text-sm font-medium text-slate-700">
          Provedor
          <select
            aria-label="Provedor"
            className="mt-1 w-full rounded-lg border border-border px-3 py-2 text-sm"
            value={provider}
            onChange={(event) =>
              setProvider(event.target.value as NetworkProviderType)
            }
            disabled={busy}
          >
            {NETWORK_PROVIDER_TYPES.map((item) => (
              <option key={item} value={item}>
                {item}
              </option>
            ))}
          </select>
        </label>
        {needsConfig && (
          <>
            <Input
              label="URL base"
              name="base_url"
              value={baseUrl}
              onChange={(event) => setBaseUrl(event.target.value)}
              disabled={busy}
            />
            <Input
              label="API key"
              name="api_key"
              type="password"
              value={apiKey}
              onChange={(event) => setApiKey(event.target.value)}
              disabled={busy}
            />
            <Input
              label="Application ID"
              name="application_id"
              value={applicationId}
              onChange={(event) => setApplicationId(event.target.value)}
              disabled={busy}
            />
            {provider === 'ttn' && (
              <>
                <Input
                  label="Frequency plan"
                  name="frequency_plan_id"
                  value={frequencyPlanId}
                  onChange={(event) =>
                    setFrequencyPlanId(event.target.value)
                  }
                  disabled={busy}
                />
                <Input
                  label="LoRaWAN version"
                  name="lorawan_version"
                  value={lorawanVersion}
                  onChange={(event) =>
                    setLorawanVersion(event.target.value)
                  }
                  disabled={busy}
                />
                <Input
                  label="LoRaWAN PHY version"
                  name="lorawan_phy_version"
                  value={lorawanPhyVersion}
                  onChange={(event) =>
                    setLorawanPhyVersion(event.target.value)
                  }
                  disabled={busy}
                />
              </>
            )}
          </>
        )}
        <label className="flex items-center gap-2 text-sm text-slate-700">
          <input
            type="checkbox"
            className="h-4 w-4 rounded border-slate-300 text-primary-500 focus:ring-primary-500"
            checked={isDefault}
            onChange={(event) => setIsDefault(event.target.checked)}
            disabled={busy}
          />
          Conexão padrão
        </label>
      </form>
    </Modal>
  );
}

interface RevealTokenModalProps {
  connection: NetworkConnectionWithToken;
  title: string;
  onClose: () => void;
}

function RevealTokenModal({
  connection,
  title,
  onClose,
}: RevealTokenModalProps) {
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
      await navigator.clipboard.writeText(connection.ingest_token);
      setStatus('copied');
    } catch {
      setStatus('error');
    }
    scheduleReset();
  }

  return (
    <Modal
      open
      onClose={onClose}
      title={title}
      footer={<Button onClick={onClose}>Concluir</Button>}
    >
      <div className="space-y-3">
        <Alert variant="info">
          Copie o token agora. Ele não será exibido novamente.
        </Alert>
        <code className="block break-all rounded-lg bg-slate-100 px-3 py-2 font-mono text-xs text-slate-800">
          {connection.ingest_token}
        </code>
        <div className="flex items-center gap-2">
          <Button
            type="button"
            variant="secondary"
            onClick={copy}
            aria-label="Copiar token de ingestão"
          >
            {status === 'copied'
              ? 'Copiado!'
              : status === 'error'
                ? 'Falha ao copiar'
                : 'Copiar token'}
          </Button>
          <span role="status" aria-live="polite" className="text-xs text-muted">
            {status === 'copied' ? 'Token copiado' : ''}
          </span>
        </div>
      </div>
    </Modal>
  );
}

export function NetworkConnectionsCard({
  tenantId,
  appId,
}: NetworkConnectionsCardProps) {
  const { data, error, loading, reload } = useAsyncData(
    () => networkConnectionService.list(tenantId, appId),
    [tenantId, appId],
  );

  const [formOpen, setFormOpen] = useState(false);
  const [busy, setBusy] = useState(false);
  const [actionError, setActionError] = useState('');
  const [revealed, setRevealed] =
    useState<NetworkConnectionWithToken | null>(null);
  const [revealedTitle, setRevealedTitle] = useState('Token criado');
  const [rotating, setRotating] = useState<NetworkConnection | null>(null);
  const [deleting, setDeleting] = useState<NetworkConnection | null>(null);

  const connections = data ?? [];

  async function createConnection(values: CreateNetworkConnectionInput) {
    setActionError('');
    setBusy(true);
    try {
      const created = await networkConnectionService.create(
        tenantId,
        appId,
        values,
      );
      setFormOpen(false);
      setRevealedTitle('Token de ingestão criado');
      setRevealed(created);
      reload();
    } catch (err) {
      setActionError(getErrorMessage(err));
    } finally {
      setBusy(false);
    }
  }

  async function rotateToken() {
    if (!rotating) return;
    setActionError('');
    setBusy(true);
    try {
      const rotated = await networkConnectionService.rotateIngestToken(
        tenantId,
        appId,
        rotating.id,
      );
      setRotating(null);
      setRevealedTitle('Token de ingestão rotacionado');
      setRevealed(rotated);
      reload();
    } catch (err) {
      setActionError(getErrorMessage(err));
    } finally {
      setBusy(false);
    }
  }

  async function deleteConnection() {
    if (!deleting) return;
    setActionError('');
    setBusy(true);
    try {
      await networkConnectionService.remove(tenantId, appId, deleting.id);
      setDeleting(null);
      reload();
    } catch (err) {
      setActionError(getErrorMessage(err));
    } finally {
      setBusy(false);
    }
  }

  const columns: Column<NetworkConnection>[] = [
    {
      key: 'name',
      header: 'Nome',
      render: (connection) => (
        <span className="font-medium text-slate-800">{connection.name}</span>
      ),
    },
    {
      key: 'provider_type',
      header: 'Provedor',
      render: (connection) => (
        <Badge color="blue">{connection.provider_type}</Badge>
      ),
    },
    {
      key: 'config',
      header: 'Config',
      render: (connection) => (
        <span className="font-mono text-xs text-slate-600">
          {configSummary(connection)}
        </span>
      ),
    },
    {
      key: 'is_default',
      header: 'Padrão',
      render: (connection) =>
        connection.is_default ? (
          <Badge color="green">Padrão</Badge>
        ) : (
          <Badge color="gray">—</Badge>
        ),
    },
    {
      key: 'created_at',
      header: 'Criada em',
      render: (connection) => formatDate(connection.created_at),
    },
    {
      key: 'actions',
      header: '',
      className: 'text-right',
      render: (connection) => (
        <div className="flex justify-end gap-1">
          <Button
            variant="ghost"
            className="px-2 py-1 text-xs"
            aria-label={`Rotacionar token ${connection.name}`}
            onClick={() => setRotating(connection)}
          >
            Rotacionar token
          </Button>
          <Button
            variant="ghost"
            aria-label={`Excluir conexão ${connection.name}`}
            onClick={() => setDeleting(connection)}
          >
            <Trash className="h-4 w-4 text-red-500" />
          </Button>
        </div>
      ),
    },
  ];

  return (
    <Card
      title="Conexões de rede"
      action={
        <Button onClick={() => setFormOpen(true)}>
          <Plus className="h-4 w-4" />
          Nova conexão
        </Button>
      }
    >
      <div className="space-y-3">
        {actionError && <Alert variant="error">{actionError}</Alert>}
        {error ? (
          <Alert variant="error" onRetry={reload}>
            {error}
          </Alert>
        ) : loading ? (
          <div className="flex justify-center py-8">
            <Spinner />
          </div>
        ) : connections.length === 0 ? (
          <EmptyState
            title="Nenhuma conexão de rede"
            description="Crie uma conexão para receber uplinks de um provedor southbound."
          />
        ) : (
          <Table
            columns={columns}
            rows={connections}
            rowKey={(connection) => connection.id}
          />
        )}
      </div>

      {formOpen && (
        <ConnectionFormModal
          open
          busy={busy}
          error={actionError}
          onClose={() => {
            setFormOpen(false);
            setActionError('');
          }}
          onSubmit={createConnection}
        />
      )}

      {revealed && (
        <RevealTokenModal
          connection={revealed}
          title={revealedTitle}
          onClose={() => setRevealed(null)}
        />
      )}

      <ConfirmDialog
        open={rotating !== null}
        title="Rotacionar token"
        message={`Rotacionar o token de "${rotating?.name}"? O token atual será invalidado imediatamente.`}
        confirmLabel="Rotacionar"
        danger
        loading={busy}
        onConfirm={rotateToken}
        onCancel={() => setRotating(null)}
      />

      <ConfirmDialog
        open={deleting !== null}
        title="Excluir conexão"
        message={`Excluir a conexão "${deleting?.name}"? Uplinks desse provedor deixarão de ser aceitos.`}
        confirmLabel="Excluir"
        loading={busy}
        onConfirm={deleteConnection}
        onCancel={() => setDeleting(null)}
      />
    </Card>
  );
}
