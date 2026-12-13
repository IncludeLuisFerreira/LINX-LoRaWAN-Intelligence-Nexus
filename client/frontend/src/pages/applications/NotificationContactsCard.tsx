import { useState, type FormEvent } from 'react';
import { Card } from '../../components/ui/Card';
import { Button } from '../../components/ui/Button';
import { Input } from '../../components/ui/Input';
import { Select } from '../../components/ui/Select';
import { Table, type Column } from '../../components/ui/Table';
import { Alert } from '../../components/ui/Alert';
import { Spinner } from '../../components/ui/Spinner';
import { EmptyState } from '../../components/ui/EmptyState';
import { ConfirmDialog } from '../../components/ui/ConfirmDialog';
import { useAsyncData } from '../../hooks/useAsyncData';
import { getErrorMessage } from '../../services/api';
import {
  notificationContactService,
  type NotificationContact,
} from '../../services/notificationContact';

const channelOptions = [
  { value: 'email', label: 'E-mail' },
  { value: 'telegram', label: 'Telegram' },
];

type Channel = NotificationContact['channel'];

export function NotificationContactsCard({ appId }: { appId: string }) {
  const { data, error, loading, reload } = useAsyncData(
    () => notificationContactService.list(appId),
    [appId],
  );
  const contacts = data ?? [];

  const [channel, setChannel] = useState<Channel>('email');
  const [label, setLabel] = useState('');
  const [value, setValue] = useState('');
  const [editing, setEditing] = useState<NotificationContact | null>(null);
  const [deleting, setDeleting] = useState<NotificationContact | null>(null);
  const [busy, setBusy] = useState(false);
  const [formError, setFormError] = useState('');
  const [deleteError, setDeleteError] = useState('');

  function resetForm() {
    setEditing(null);
    setChannel('email');
    setLabel('');
    setValue('');
    setFormError('');
  }

  function startEdit(contact: NotificationContact) {
    setEditing(contact);
    setChannel(contact.channel);
    setLabel(contact.label ?? '');
    setValue(contact.value);
    setFormError('');
  }

  async function save(event: FormEvent) {
    event.preventDefault();
    if (!value.trim()) {
      setFormError('Informe o destino.');
      return;
    }
    setBusy(true);
    setFormError('');
    try {
      if (editing) {
        await notificationContactService.update(appId, editing.id, {
          label: label.trim() || null,
          value: value.trim(),
        });
      } else {
        await notificationContactService.create(appId, {
          channel,
          label: label.trim() || null,
          value: value.trim(),
        });
      }
      resetForm();
      reload();
    } catch (err) {
      setFormError(getErrorMessage(err));
    } finally {
      setBusy(false);
    }
  }

  async function confirmDelete() {
    if (!deleting) return;
    setBusy(true);
    setDeleteError('');
    try {
      await notificationContactService.remove(appId, deleting.id);
      setDeleting(null);
      reload();
    } catch (err) {
      setDeleteError(getErrorMessage(err));
    } finally {
      setBusy(false);
    }
  }

  const columns: Column<NotificationContact>[] = [
    {
      key: 'channel',
      header: 'Canal',
      render: (contact) =>
        contact.channel === 'email' ? 'E-mail' : 'Telegram',
    },
    {
      key: 'label',
      header: 'Apelido',
      render: (contact) => contact.label ?? '—',
    },
    { key: 'value', header: 'Destino' },
    {
      key: 'actions',
      header: '',
      className: 'text-right',
      render: (contact) => (
        <div className="flex justify-end gap-2">
          <Button variant="secondary" onClick={() => startEdit(contact)}>
            Editar
          </Button>
          <Button
            variant="danger"
            onClick={() => {
              setDeleteError('');
              setDeleting(contact);
            }}
          >
            Excluir
          </Button>
        </div>
      ),
    },
  ];

  return (
    <Card title="Contatos de notificação">
      <form className="space-y-4" onSubmit={save}>
        <div className="grid gap-4 sm:grid-cols-3">
          <Select
            id="nc-channel"
            label="Canal"
            options={channelOptions}
            value={channel}
            disabled={editing !== null}
            onChange={(event) => setChannel(event.target.value as Channel)}
          />
          <Input
            id="nc-label"
            label="Apelido (opcional)"
            value={label}
            onChange={(event) => setLabel(event.target.value)}
          />
          <Input
            id="nc-value"
            label={channel === 'email' ? 'E-mail' : 'Chat ID Telegram'}
            value={value}
            onChange={(event) => setValue(event.target.value)}
          />
        </div>
        {formError && <Alert variant="error">{formError}</Alert>}
        <div className="flex gap-2">
          <Button type="submit" loading={busy}>
            {editing ? 'Salvar' : 'Adicionar contato'}
          </Button>
          {editing && (
            <Button type="button" variant="secondary" onClick={resetForm}>
              Cancelar
            </Button>
          )}
        </div>
      </form>

      <div className="mt-4">
        {loading && (
          <div className="flex justify-center py-6">
            <Spinner size="lg" />
          </div>
        )}
        {!loading && error && (
          <Alert variant="error" onRetry={reload}>
            {error}
          </Alert>
        )}
        {!loading && !error && contacts.length === 0 && (
          <EmptyState
            title="Nenhum contato"
            description="Cadastre e-mails ou chats do Telegram para usar nas regras."
          />
        )}
        {!loading && !error && contacts.length > 0 && (
          <Table
            columns={columns}
            rows={contacts}
            rowKey={(contact) => contact.id}
          />
        )}
      </div>

      <ConfirmDialog
        open={deleting !== null}
        title="Excluir contato"
        message={`Excluir "${deleting?.label ?? deleting?.value ?? ''}"?`}
        confirmLabel="Excluir"
        loading={busy}
        error={deleteError}
        onConfirm={confirmDelete}
        onCancel={() => setDeleting(null)}
      />
    </Card>
  );
}
