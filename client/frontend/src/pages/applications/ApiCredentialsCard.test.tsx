import { beforeEach, describe, expect, it, vi } from 'vitest';
import { render, screen, waitFor, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { ApiCredentialsCard } from './ApiCredentialsCard';
import { DEFAULT_API_CREDENTIAL_SCOPES } from '../../services/apiCredential';

const serviceMock = vi.hoisted(() => ({
  list: vi.fn(),
  create: vi.fn(),
  rotate: vi.fn(),
  revoke: vi.fn(),
}));

vi.mock('../../services/apiCredential', async (importOriginal) => {
  const actual =
    await importOriginal<typeof import('../../services/apiCredential')>();
  return { ...actual, apiCredentialService: serviceMock };
});

const credential = {
  id: 'cred-1',
  name: 'Integração ERP',
  key_prefix: 'linx_live_ab12',
  scopes: ['apps:read', 'telemetry:read'],
  expires_at: null,
  revoked_at: null,
  last_used_at: null,
  created_at: '2026-12-12T10:00:00Z',
};

function renderCard() {
  return render(<ApiCredentialsCard tenantId="t1" appId="a1" />);
}

describe('ApiCredentialsCard', () => {
  beforeEach(() => {
    vi.clearAllMocks();
    localStorage.clear();
    sessionStorage.clear();
    serviceMock.list.mockResolvedValue([credential]);
  });

  it('lists credentials with the masked key prefix and scopes', async () => {
    renderCard();

    expect(await screen.findByText('Integração ERP')).toBeInTheDocument();
    expect(screen.getByText(/linx_live_ab12••/)).toBeInTheDocument();
    expect(screen.getByText('apps:read')).toBeInTheDocument();
    expect(screen.getByText('Ativa')).toBeInTheDocument();
    expect(serviceMock.list).toHaveBeenCalledWith('t1', 'a1');
  });

  it('asks for confirmation before revoking and reloads the list', async () => {
    serviceMock.revoke.mockResolvedValue(undefined);

    renderCard();
    await screen.findByText('Integração ERP');

    await userEvent.click(
      screen.getByRole('button', { name: 'Revogar chave Integração ERP' }),
    );
    const dialog = screen.getByRole('dialog', { name: 'Revogar chave' });
    expect(dialog).toBeInTheDocument();

    await userEvent.click(
      within(dialog).getByRole('button', { name: 'Revogar' }),
    );

    expect(serviceMock.revoke).toHaveBeenCalledWith('t1', 'a1', 'cred-1');
    await waitFor(() =>
      expect(serviceMock.list).toHaveBeenCalledTimes(2),
    );
  });

  it('creates a key with default scopes and never persists the key', async () => {
    serviceMock.list.mockResolvedValue([]);
    serviceMock.create.mockResolvedValue({
      ...credential,
      key: 'linx_live_secret_123',
    });

    const { unmount } = renderCard();
    await screen.findByText('Nenhuma chave de API');

    await userEvent.click(
      screen.getByRole('button', { name: 'Nova chave' }),
    );
    const dialog = screen.getByRole('dialog', { name: 'Nova chave de API' });

    expect(within(dialog).getByLabelText('apps:read')).toBeChecked();
    expect(within(dialog).getByLabelText('devices:write')).not.toBeChecked();

    await userEvent.type(within(dialog).getByLabelText('Nome'), 'Integração');
    await userEvent.click(
      within(dialog).getByRole('button', { name: 'Criar chave' }),
    );

    expect(serviceMock.create).toHaveBeenCalledWith('t1', 'a1', {
      name: 'Integração',
      scopes: [...DEFAULT_API_CREDENTIAL_SCOPES],
    });
    expect(await screen.findByText('linx_live_secret_123')).toBeInTheDocument();

    expect(JSON.stringify(localStorage)).not.toContain('linx_live_secret_123');
    expect(JSON.stringify(sessionStorage)).not.toContain(
      'linx_live_secret_123',
    );
    expect(document.cookie).not.toContain('linx_live_secret_123');

    await userEvent.click(screen.getByRole('button', { name: 'Concluir' }));
    expect(
      screen.queryByText('linx_live_secret_123'),
    ).not.toBeInTheDocument();

    unmount();
    expect(JSON.stringify(localStorage)).not.toContain('linx_live_secret_123');
    expect(JSON.stringify(sessionStorage)).not.toContain(
      'linx_live_secret_123',
    );
    expect(document.cookie).not.toContain('linx_live_secret_123');
  });

  it('rotates a credential and shows the new key once', async () => {
    serviceMock.rotate.mockResolvedValue({
      ...credential,
      key: 'linx_live_rotated_456',
    });

    renderCard();
    await screen.findByText('Integração ERP');

    await userEvent.click(
      screen.getByRole('button', { name: 'Rotacionar chave Integração ERP' }),
    );
    const dialog = screen.getByRole('dialog', { name: 'Rotacionar chave' });
    await userEvent.click(
      within(dialog).getByRole('button', { name: 'Rotacionar' }),
    );

    expect(serviceMock.rotate).toHaveBeenCalledWith('t1', 'a1', 'cred-1');
    expect(
      await screen.findByText('linx_live_rotated_456'),
    ).toBeInTheDocument();
  });
});
