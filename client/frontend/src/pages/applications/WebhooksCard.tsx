import { useEffect, useRef, useState, type FormEvent } from 'react';
import {
  webhookService,
  type CreateWebhookInput,
  type UpdateWebhookInput,
  type WebhookDelivery,
  type WebhookEndpoint,
  type WebhookEndpointCreated,
} from '../../services/webhook';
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

interface WebhooksCardProps {
  tenantId: string;
  appId: string;
}

function parseEvents(value: string): string[] {
  return value
    .split(',')
    .map((event) => event.trim())
    .filter((event) => event.length > 0);
}

function isHttpUrl(value: string): boolean {
  try {
    const url = new URL(value);
    return url.protocol === 'http:' || url.protocol === 'https:';
  } catch {
    return false;
  }
}

function deliveryBadgeColor(
  status: string,
): 'green' | 'gray' | 'red' | 'blue' {
  if (status === 'success') return 'green';
  if (status === 'failed' || status === 'dead') return 'red';
  if (status === 'pending' || status === 'retrying') return 'blue';
  return 'gray';
}

interface WebhookFormModalProps {
  initial: WebhookEndpoint | null;
  busy: boolean;
  error: string;
  onClose: () => void;
  onSubmit: (values: CreateWebhookInput) => void;
}

function WebhookFormModal({
  initial,
  busy,
  error,
  onClose,
  onSubmit,
}: WebhookFormModalProps) {
  const [url, setUrl] = useState(initial?.url ?? '');
  const [events, setEvents] = useState(
    initial ? initial.events.join(', ') : 'up',
  );
  const [enabled, setEnabled] = useState(initial?.enabled ?? true);
  const [validation, setValidation] = useState('');

  function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    const trimmedUrl = url.trim();
    if (!isHttpUrl(trimmedUrl)) {
      setValidation('Informe uma URL HTTP(S) válida.');
      return;
    }
    const parsedEvents = parseEvents(events);
    if (parsedEvents.length === 0) {
      setValidation('Informe ao menos um evento.');
      return;
    }
    setValidation('');
    onSubmit({ url: trimmedUrl, events: parsedEvents, enabled });
  }

  return (
    <Modal
      open
      onClose={onClose}
      title={initial ? 'Editar webhook' : 'Novo webhook'}
      footer={
        <>
          <Button variant="secondary" onClick={onClose} disabled={busy}>
            Cancelar
          </Button>
          <Button type="submit" form="webhook-form" loading={busy}>
            Salvar
          </Button>
        </>
      }
    >
      <form id="webhook-form" className="space-y-4" onSubmit={submit}>
        {(validation || error) && (
          <Alert variant="error">{validation || error}</Alert>
        )}
        <Input
          label="URL"
          name="url"
          type="url"
          placeholder="https://exemplo.com/webhooks/linx"
          value={url}
          onChange={(event) => setUrl(event.target.value)}
          disabled={busy}
        />
        <Input
          label="Eventos"
          name="events"
          placeholder="up, join, ack"
          value={events}
          onChange={(event) => setEvents(event.target.value)}
          disabled={busy}
        />
        <p className="text-xs text-muted">
          Separe os tipos de evento por vírgula.
        </p>
        <label className="flex items-center gap-2 text-sm text-slate-700">
          <input
            type="checkbox"
            className="h-4 w-4 rounded border-slate-300 text-primary-500 focus:ring-primary-500"
            checked={enabled}
            onChange={(event) => setEnabled(event.target.checked)}
            aria-label="Webhook ativo"
            disabled={busy}
          />
          Webhook ativo
        </label>
      </form>
    </Modal>
  );
}

interface WebhookSecretModalProps {
  endpoint: WebhookEndpointCreated;
  onClose: () => void;
}

function WebhookSecretModal({ endpoint, onClose }: WebhookSecretModalProps) {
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
      await navigator.clipboard.writeText(endpoint.secret);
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
      title="Webhook criado"
      footer={<Button onClick={onClose}>Concluir</Button>}
    >
      <div className="space-y-3">
        <Alert variant="info">
          Copie o segredo agora. Ele não será exibido novamente.
        </Alert>
        <code className="block break-all rounded-lg bg-slate-100 px-3 py-2 font-mono text-xs text-slate-800">
          {endpoint.secret}
        </code>
        <div className="flex items-center gap-2">
          <Button
            type="button"
            variant="secondary"
            onClick={copy}
            aria-label="Copiar segredo do webhook"
          >
            {status === 'copied'
              ? 'Copiado!'
              : status === 'error'
                ? 'Falha ao copiar'
                : 'Copiar segredo'}
          </Button>
          <span role="status" aria-live="polite" className="text-xs text-muted">
            {status === 'copied' ? 'Segredo copiado' : ''}
          </span>
        </div>
      </div>
    </Modal>
  );
}

interface DeliveriesModalProps {
  tenantId: string;
  appId: string;
  webhook: WebhookEndpoint;
  onClose: () => void;
}

function DeliveriesModal({
  tenantId,
  appId,
  webhook,
  onClose,
}: DeliveriesModalProps) {
  const { data, error, loading, reload } = useAsyncData(
    () => webhookService.listDeliveries(tenantId, appId, webhook.id),
    [tenantId, appId, webhook.id],
  );

  const columns: Column<WebhookDelivery>[] = [
    {
      key: 'event_type',
      header: 'Evento',
      render: (delivery) => (
        <span className="font-mono text-xs">{delivery.event_type}</span>
      ),
    },
    {
      key: 'status',
      header: 'Status',
      render: (delivery) => (
        <Badge color={deliveryBadgeColor(delivery.status)}>
          {delivery.status}
        </Badge>
      ),
    },
    {
      key: 'attempts',
      header: 'Tentativas',
      render: (delivery) => delivery.attempts,
    },
    {
      key: 'last_status_code',
      header: 'Código',
      render: (delivery) => delivery.last_status_code ?? '—',
    },
    {
      key: 'created_at',
      header: 'Criada em',
      render: (delivery) => formatDate(delivery.created_at),
    },
    {
      key: 'last_error',
      header: 'Erro',
      render: (delivery) => delivery.last_error ?? '—',
    },
  ];

  return (
    <Modal open onClose={onClose} title="Entregas do webhook">
      <div className="space-y-3">
        <p className="break-all text-xs text-muted">{webhook.url}</p>
        {error ? (
          <Alert variant="error" onRetry={reload}>
            {error}
          </Alert>
        ) : loading ? (
          <div className="flex justify-center py-8">
            <Spinner />
          </div>
        ) : (data ?? []).length === 0 ? (
          <EmptyState
            title="Nenhuma entrega"
            description="As entregas aparecem aqui após o primeiro evento."
          />
        ) : (
          <Table
            columns={columns}
            rows={data ?? []}
            rowKey={(delivery) => String(delivery.id)}
          />
        )}
      </div>
    </Modal>
  );
}

export function WebhooksCard({ tenantId, appId }: WebhooksCardProps) {
  const { data, error, loading, reload } = useAsyncData(
    () => webhookService.list(tenantId, appId),
    [tenantId, appId],
  );

  const [formOpen, setFormOpen] = useState(false);
  const [editing, setEditing] = useState<WebhookEndpoint | null>(null);
  const [busy, setBusy] = useState(false);
  const [actionError, setActionError] = useState('');
  const [secret, setSecret] = useState<WebhookEndpointCreated | null>(null);
  const [deleting, setDeleting] = useState<WebhookEndpoint | null>(null);
  const [deliveriesFor, setDeliveriesFor] =
    useState<WebhookEndpoint | null>(null);

  const webhooks = data ?? [];

  function openCreate() {
    setEditing(null);
    setActionError('');
    setFormOpen(true);
  }

  function openEdit(webhook: WebhookEndpoint) {
    setEditing(webhook);
    setActionError('');
    setFormOpen(true);
  }

  async function saveWebhook(values: CreateWebhookInput) {
    setActionError('');
    setBusy(true);
    try {
      if (editing) {
        const update: UpdateWebhookInput = {
          url: values.url,
          events: values.events,
          enabled: values.enabled,
        };
        await webhookService.patch(tenantId, appId, editing.id, update);
        setFormOpen(false);
      } else {
        const created = await webhookService.create(tenantId, appId, values);
        setFormOpen(false);
        setSecret(created);
      }
      reload();
    } catch (err) {
      setActionError(getErrorMessage(err));
    } finally {
      setBusy(false);
    }
  }

  async function deleteWebhook() {
    if (!deleting) return;
    setActionError('');
    setBusy(true);
    try {
      await webhookService.remove(tenantId, appId, deleting.id);
      setDeleting(null);
      reload();
    } catch (err) {
      setActionError(getErrorMessage(err));
    } finally {
      setBusy(false);
    }
  }

  const columns: Column<WebhookEndpoint>[] = [
    {
      key: 'url',
      header: 'URL',
      render: (webhook) => (
        <code className="break-all font-mono text-xs text-slate-700">
          {webhook.url}
        </code>
      ),
    },
    {
      key: 'events',
      header: 'Eventos',
      render: (webhook) => (
        <div className="flex flex-wrap gap-1">
          {webhook.events.map((event) => (
            <Badge key={event} color="blue">
              {event}
            </Badge>
          ))}
        </div>
      ),
    },
    {
      key: 'enabled',
      header: 'Status',
      render: (webhook) => (
        <Badge color={webhook.enabled ? 'green' : 'gray'}>
          {webhook.enabled ? 'Ativo' : 'Desativado'}
        </Badge>
      ),
    },
    {
      key: 'created_at',
      header: 'Criado em',
      render: (webhook) => formatDate(webhook.created_at),
    },
    {
      key: 'actions',
      header: '',
      className: 'text-right',
      render: (webhook) => (
        <div className="flex justify-end gap-1">
          <Button
            variant="ghost"
            className="px-2 py-1 text-xs"
            aria-label={`Entregas do webhook ${webhook.url}`}
            onClick={() => setDeliveriesFor(webhook)}
          >
            Entregas
          </Button>
          <Button
            variant="ghost"
            className="px-2 py-1 text-xs"
            aria-label={`Editar webhook ${webhook.url}`}
            onClick={() => openEdit(webhook)}
          >
            Editar
          </Button>
          <Button
            variant="ghost"
            aria-label={`Excluir webhook ${webhook.url}`}
            onClick={() => setDeleting(webhook)}
          >
            <Trash className="h-4 w-4 text-red-500" />
          </Button>
        </div>
      ),
    },
  ];

  return (
    <Card
      title="Webhooks"
      action={
        <Button onClick={openCreate}>
          <Plus className="h-4 w-4" />
          Novo webhook
        </Button>
      }
    >
      <div className="space-y-3">
        {actionError && !formOpen && (
          <Alert variant="error">{actionError}</Alert>
        )}
        {error ? (
          <Alert variant="error" onRetry={reload}>
            {error}
          </Alert>
        ) : loading ? (
          <div className="flex justify-center py-8">
            <Spinner />
          </div>
        ) : webhooks.length === 0 ? (
          <EmptyState
            title="Nenhum webhook"
            description="Cadastre um endpoint para receber a telemetria desta aplicação por push."
          />
        ) : (
          <Table
            columns={columns}
            rows={webhooks}
            rowKey={(webhook) => webhook.id}
          />
        )}
      </div>

      {formOpen && (
        <WebhookFormModal
          initial={editing}
          busy={busy}
          error={actionError}
          onClose={() => {
            setFormOpen(false);
            setActionError('');
          }}
          onSubmit={saveWebhook}
        />
      )}

      {secret && (
        <WebhookSecretModal
          endpoint={secret}
          onClose={() => setSecret(null)}
        />
      )}

      <ConfirmDialog
        open={deleting !== null}
        title="Excluir webhook"
        message={`Excluir o webhook "${deleting?.url}"? Esta ação é irreversível.`}
        confirmLabel="Excluir"
        loading={busy}
        onConfirm={deleteWebhook}
        onCancel={() => setDeleting(null)}
      />

      {deliveriesFor && (
        <DeliveriesModal
          tenantId={tenantId}
          appId={appId}
          webhook={deliveriesFor}
          onClose={() => setDeliveriesFor(null)}
        />
      )}
    </Card>
  );
}
