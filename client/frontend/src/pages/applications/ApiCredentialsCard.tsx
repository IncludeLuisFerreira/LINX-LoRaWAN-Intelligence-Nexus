import { useEffect, useRef, useState, type FormEvent } from 'react';
import {
  apiCredentialService,
  API_CREDENTIAL_SCOPES,
  DEFAULT_API_CREDENTIAL_SCOPES,
  type ApiCredential,
  type ApiCredentialScope,
  type ApiCredentialWithKey,
  type CreateApiCredentialInput,
} from '../../services/apiCredential';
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

interface ApiCredentialsCardProps {
  tenantId: string;
  appId: string;
}

function credentialStatus(credential: ApiCredential): {
  label: string;
  color: 'green' | 'gray' | 'red';
} {
  if (credential.revoked_at) {
    return { label: 'Revogada', color: 'red' };
  }
  if (
    credential.expires_at &&
    new Date(credential.expires_at).getTime() <= Date.now()
  ) {
    return { label: 'Expirada', color: 'red' };
  }
  return { label: 'Ativa', color: 'green' };
}

/** Prefixo de lookup; a chave completa jamais é listada. */
function maskedPrefix(prefix: string): string {
  return `${prefix}••••••••`;
}

interface CredentialFormModalProps {
  open: boolean;
  busy: boolean;
  error: string;
  onClose: () => void;
  onSubmit: (values: CreateApiCredentialInput) => void;
}

function CredentialFormModal({
  open,
  busy,
  error,
  onClose,
  onSubmit,
}: CredentialFormModalProps) {
  const [name, setName] = useState('');
  const [scopes, setScopes] = useState<string[]>([
    ...DEFAULT_API_CREDENTIAL_SCOPES,
  ]);
  const [validation, setValidation] = useState('');

  function toggleScope(scope: ApiCredentialScope) {
    setScopes((current) =>
      current.includes(scope)
        ? current.filter((item) => item !== scope)
        : [...current, scope],
    );
  }

  function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    const trimmed = name.trim();
    if (!trimmed) {
      setValidation('Informe um nome para a chave.');
      return;
    }
    if (scopes.length === 0) {
      setValidation('Selecione ao menos um escopo.');
      return;
    }
    setValidation('');
    onSubmit({ name: trimmed, scopes });
  }

  return (
    <Modal
      open={open}
      onClose={onClose}
      title="Nova chave de API"
      footer={
        <>
          <Button variant="secondary" onClick={onClose} disabled={busy}>
            Cancelar
          </Button>
          <Button
            type="submit"
            form="api-credential-form"
            loading={busy}
          >
            Criar chave
          </Button>
        </>
      }
    >
      <form
        id="api-credential-form"
        className="space-y-4"
        onSubmit={submit}
      >
        {(validation || error) && (
          <Alert variant="error">{validation || error}</Alert>
        )}
        <Input
          label="Nome"
          name="name"
          placeholder="Ex: Integração ERP"
          value={name}
          onChange={(event) => setName(event.target.value)}
          disabled={busy}
        />
        <fieldset>
          <legend className="text-sm font-medium text-slate-700">
            Escopos
          </legend>
          <p className="mt-1 text-xs text-muted">
            Escopos de escrita exigem seleção explícita.
          </p>
          <div className="mt-2 grid grid-cols-2 gap-2">
            {API_CREDENTIAL_SCOPES.map((scope) => (
              <label
                key={scope}
                className="flex items-center gap-2 rounded-lg border border-border px-3 py-2 text-sm text-slate-700"
              >
                <input
                  type="checkbox"
                  className="h-4 w-4 rounded border-slate-300 text-primary-500 focus:ring-primary-500"
                  checked={scopes.includes(scope)}
                  onChange={() => toggleScope(scope)}
                  aria-label={scope}
                  disabled={busy}
                />
                <span className="font-mono text-xs">{scope}</span>
              </label>
            ))}
          </div>
        </fieldset>
      </form>
    </Modal>
  );
}

interface RevealKeyModalProps {
  credential: ApiCredentialWithKey;
  title: string;
  onClose: () => void;
}

function RevealKeyModal({ credential, title, onClose }: RevealKeyModalProps) {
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
      await navigator.clipboard.writeText(credential.key);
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
          Copie a chave agora. Ela não será exibida novamente.
        </Alert>
        <code className="block break-all rounded-lg bg-slate-100 px-3 py-2 font-mono text-xs text-slate-800">
          {credential.key}
        </code>
        <div className="flex items-center gap-2">
          <Button
            type="button"
            variant="secondary"
            onClick={copy}
            aria-label="Copiar chave de API"
          >
            {status === 'copied'
              ? 'Copiado!'
              : status === 'error'
                ? 'Falha ao copiar'
                : 'Copiar chave'}
          </Button>
          <span role="status" aria-live="polite" className="text-xs text-muted">
            {status === 'copied' ? 'Chave copiada' : ''}
          </span>
        </div>
      </div>
    </Modal>
  );
}

export function ApiCredentialsCard({
  tenantId,
  appId,
}: ApiCredentialsCardProps) {
  const { data, error, loading, reload } = useAsyncData(
    () => apiCredentialService.list(tenantId, appId),
    [tenantId, appId],
  );

  const [formOpen, setFormOpen] = useState(false);
  const [busy, setBusy] = useState(false);
  const [actionError, setActionError] = useState('');
  const [revealed, setRevealed] = useState<ApiCredentialWithKey | null>(null);
  const [revealedTitle, setRevealedTitle] = useState('Chave criada');
  const [rotating, setRotating] = useState<ApiCredential | null>(null);
  const [revoking, setRevoking] = useState<ApiCredential | null>(null);

  const credentials = data ?? [];

  async function createCredential(values: CreateApiCredentialInput) {
    setActionError('');
    setBusy(true);
    try {
      const created = await apiCredentialService.create(
        tenantId,
        appId,
        values,
      );
      setFormOpen(false);
      setRevealedTitle('Chave criada');
      setRevealed(created);
      reload();
    } catch (err) {
      setActionError(getErrorMessage(err));
    } finally {
      setBusy(false);
    }
  }

  async function rotateCredential() {
    if (!rotating) return;
    setActionError('');
    setBusy(true);
    try {
      const rotated = await apiCredentialService.rotate(
        tenantId,
        appId,
        rotating.id,
      );
      setRotating(null);
      setRevealedTitle('Chave rotacionada');
      setRevealed(rotated);
      reload();
    } catch (err) {
      setActionError(getErrorMessage(err));
    } finally {
      setBusy(false);
    }
  }

  async function revokeCredential() {
    if (!revoking) return;
    setActionError('');
    setBusy(true);
    try {
      await apiCredentialService.revoke(tenantId, appId, revoking.id);
      setRevoking(null);
      reload();
    } catch (err) {
      setActionError(getErrorMessage(err));
    } finally {
      setBusy(false);
    }
  }

  const columns: Column<ApiCredential>[] = [
    {
      key: 'name',
      header: 'Nome',
      render: (credential) => (
        <span className="font-medium text-slate-800">{credential.name}</span>
      ),
    },
    {
      key: 'key_prefix',
      header: 'Chave',
      render: (credential) => (
        <code className="font-mono text-xs text-slate-600">
          {maskedPrefix(credential.key_prefix)}
        </code>
      ),
    },
    {
      key: 'scopes',
      header: 'Escopos',
      render: (credential) => (
        <div className="flex flex-wrap gap-1">
          {credential.scopes.map((scope) => (
            <Badge key={scope} color="blue">
              {scope}
            </Badge>
          ))}
        </div>
      ),
    },
    {
      key: 'status',
      header: 'Status',
      render: (credential) => {
        const status = credentialStatus(credential);
        return <Badge color={status.color}>{status.label}</Badge>;
      },
    },
    {
      key: 'last_used_at',
      header: 'Último uso',
      render: (credential) =>
        credential.last_used_at ? formatDate(credential.last_used_at) : '—',
    },
    {
      key: 'created_at',
      header: 'Criada em',
      render: (credential) => formatDate(credential.created_at),
    },
    {
      key: 'actions',
      header: '',
      className: 'text-right',
      render: (credential) => (
        <div className="flex justify-end gap-1">
          <Button
            variant="ghost"
            className="px-2 py-1 text-xs"
            aria-label={`Rotacionar chave ${credential.name}`}
            disabled={Boolean(credential.revoked_at)}
            onClick={() => setRotating(credential)}
          >
            Rotacionar
          </Button>
          <Button
            variant="ghost"
            aria-label={`Revogar chave ${credential.name}`}
            disabled={Boolean(credential.revoked_at)}
            onClick={() => setRevoking(credential)}
          >
            <Trash className="h-4 w-4 text-red-500" />
          </Button>
        </div>
      ),
    },
  ];

  return (
    <Card
      title="API Keys"
      action={
        <Button onClick={() => setFormOpen(true)}>
          <Plus className="h-4 w-4" />
          Nova chave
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
        ) : credentials.length === 0 ? (
          <EmptyState
            title="Nenhuma chave de API"
            description="Crie uma chave para permitir que integradores acessem esta aplicação."
          />
        ) : (
          <Table
            columns={columns}
            rows={credentials}
            rowKey={(credential) => credential.id}
          />
        )}
      </div>

      {formOpen && (
        <CredentialFormModal
          open
          busy={busy}
          error={actionError}
          onClose={() => {
            setFormOpen(false);
            setActionError('');
          }}
          onSubmit={createCredential}
        />
      )}

      {revealed && (
        <RevealKeyModal
          credential={revealed}
          title={revealedTitle}
          onClose={() => setRevealed(null)}
        />
      )}

      <ConfirmDialog
        open={rotating !== null}
        title="Rotacionar chave"
        message={`Rotacionar "${rotating?.name}"? A chave atual será invalidada imediatamente.`}
        confirmLabel="Rotacionar"
        danger
        loading={busy}
        onConfirm={rotateCredential}
        onCancel={() => setRotating(null)}
      />

      <ConfirmDialog
        open={revoking !== null}
        title="Revogar chave"
        message={`Revogar "${revoking?.name}"? O integrador perderá o acesso imediatamente.`}
        confirmLabel="Revogar"
        loading={busy}
        onConfirm={revokeCredential}
        onCancel={() => setRevoking(null)}
      />
    </Card>
  );
}
