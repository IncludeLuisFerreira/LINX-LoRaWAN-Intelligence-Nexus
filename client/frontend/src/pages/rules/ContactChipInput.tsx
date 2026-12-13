import { useState } from 'react';
import { Alert } from '../../components/ui/Alert';
import { Spinner } from '../../components/ui/Spinner';
import { getErrorMessage } from '../../services/api';
import {
  notificationContactService,
  type NotificationContact,
} from '../../services/notificationContact';

const EMAIL_RE = /^[^@\s]+@[^@\s]+\.[^@\s]+$/;

interface ContactChipInputProps {
  appId: string;
  channel: 'email' | 'telegram';
  contacts: NotificationContact[];
  value: string[];
  onChange: (ids: string[]) => void;
}

/**
 * Entrada de destinatários em "chips" (estilo Google Docs): digite um e-mail
 * ou chat id, Enter/vírgula/blur adiciona; clicar no × remove. Contatos novos
 * são criados sob a aplicação e reutilizados pelo id.
 */
export function ContactChipInput({
  appId,
  channel,
  contacts,
  value,
  onChange,
}: ContactChipInputProps) {
  const [draft, setDraft] = useState('');
  const [extra, setExtra] = useState<NotificationContact[]>([]);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState('');

  const pool = [...contacts, ...extra];
  const selected = value
    .map((id) => pool.find((contact) => contact.id === id))
    .filter((contact): contact is NotificationContact => contact !== undefined);

  const label =
    channel === 'email' ? 'Digite um e-mail' : 'Digite o chat id do Telegram';

  function select(id: string) {
    if (!value.includes(id)) onChange([...value, id]);
  }

  function remove(id: string) {
    onChange(value.filter((current) => current !== id));
  }

  async function add() {
    const raw = draft.trim();
    if (!raw) return;
    if (channel === 'email' && !EMAIL_RE.test(raw)) {
      setError('Informe um e-mail válido.');
      return;
    }

    const existing = pool.find(
      (contact) =>
        contact.channel === channel &&
        contact.value.toLowerCase() === raw.toLowerCase(),
    );
    if (existing) {
      select(existing.id);
      setDraft('');
      setError('');
      return;
    }

    setBusy(true);
    setError('');
    try {
      const created = await notificationContactService.create(appId, {
        channel,
        value: raw,
      });
      setExtra((previous) => [...previous, created]);
      select(created.id);
      setDraft('');
    } catch (err) {
      // Pode ser 409 (contato já existente criado em outra sessão): recarrega
      // a lista e tenta casar o valor antes de exibir erro.
      try {
        const fresh = await notificationContactService.list(appId);
        setExtra(fresh);
        const match = fresh.find(
          (contact) =>
            contact.channel === channel &&
            contact.value.toLowerCase() === raw.toLowerCase(),
        );
        if (match) {
          select(match.id);
          setDraft('');
        } else {
          setError(getErrorMessage(err));
        }
      } catch {
        setError(getErrorMessage(err));
      }
    } finally {
      setBusy(false);
    }
  }

  return (
    <div className="space-y-1">
      <label className="block text-sm font-medium text-slate-700">
        Destinatários
      </label>
      <div className="flex flex-wrap items-center gap-2 rounded-lg border border-border bg-white px-2 py-1.5">
        {selected.map((contact) => (
          <span
            key={contact.id}
            className="inline-flex items-center gap-1 rounded-full bg-primary-50 px-2 py-0.5 text-xs text-primary-700"
          >
            {contact.label
              ? `${contact.label} <${contact.value}>`
              : contact.value}
            <button
              type="button"
              aria-label={`Remover ${contact.value}`}
              className="text-primary-700 hover:text-primary-900"
              onClick={() => remove(contact.id)}
            >
              ×
            </button>
          </span>
        ))}
        <input
          className="min-w-[12rem] flex-1 border-0 bg-transparent px-1 py-1 text-sm outline-none"
          value={draft}
          placeholder={label}
          disabled={busy}
          onChange={(event) => setDraft(event.target.value)}
          onKeyDown={(event) => {
            if (event.key === 'Enter' || event.key === ',') {
              event.preventDefault();
              void add();
            }
          }}
          onBlur={() => void add()}
        />
        {busy && <Spinner />}
      </div>
      {error && <Alert variant="error">{error}</Alert>}
    </div>
  );
}
