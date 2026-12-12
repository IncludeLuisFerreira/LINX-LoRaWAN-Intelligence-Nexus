import { beforeEach, describe, expect, it, vi } from 'vitest';
import { render, screen, waitFor, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { WebhooksCard } from './WebhooksCard';

const serviceMock = vi.hoisted(() => ({
  list: vi.fn(),
  create: vi.fn(),
  patch: vi.fn(),
  remove: vi.fn(),
  listDeliveries: vi.fn(),
}));

vi.mock('../../services/webhook', async (importOriginal) => {
  const actual =
    await importOriginal<typeof import('../../services/webhook')>();
  return { ...actual, webhookService: serviceMock };
});

const endpoint = {
  id: 'wh-1',
  application_id: 'a1',
  url: 'https://example.com/hook',
  events: ['up', 'join'],
  enabled: true,
  created_at: '2026-12-12T10:00:00Z',
  updated_at: '2026-12-12T10:00:00Z',
};

const delivery = {
  id: 1,
  webhook_id: 'wh-1',
  application_id: 'a1',
  event_id: 'evt-1',
  event_type: 'up',
  status: 'success',
  attempts: 1,
  last_status_code: 200,
  last_error: null,
  next_attempt_at: null,
  created_at: '2026-12-12T10:00:00Z',
  completed_at: '2026-12-12T10:00:01Z',
};

function renderCard() {
  return render(<WebhooksCard tenantId="t1" appId="a1" />);
}

describe('WebhooksCard', () => {
  beforeEach(() => {
    vi.clearAllMocks();
    localStorage.clear();
    sessionStorage.clear();
    serviceMock.list.mockResolvedValue([endpoint]);
  });

  it('lists webhook endpoints without exposing the secret', async () => {
    renderCard();

    expect(
      await screen.findByText('https://example.com/hook'),
    ).toBeInTheDocument();
    expect(screen.getByText('up')).toBeInTheDocument();
    expect(screen.getByText('join')).toBeInTheDocument();
    expect(screen.getByText('Ativo')).toBeInTheDocument();
    expect(serviceMock.list).toHaveBeenCalledWith('t1', 'a1');
  });

  it('creates a webhook and shows the secret only once', async () => {
    serviceMock.list.mockResolvedValue([]);
    serviceMock.create.mockResolvedValue({
      ...endpoint,
      secret: 'whsec_secret_xyz',
    });

    const { unmount } = renderCard();
    await screen.findByText('Nenhum webhook');

    await userEvent.click(
      screen.getByRole('button', { name: 'Novo webhook' }),
    );
    const dialog = screen.getByRole('dialog', { name: 'Novo webhook' });

    await userEvent.type(
      within(dialog).getByLabelText('URL'),
      'https://example.com/hook',
    );
    await userEvent.click(
      within(dialog).getByRole('button', { name: 'Salvar' }),
    );

    expect(serviceMock.create).toHaveBeenCalledWith('t1', 'a1', {
      url: 'https://example.com/hook',
      events: ['up'],
      enabled: true,
    });
    expect(await screen.findByText('whsec_secret_xyz')).toBeInTheDocument();

    expect(JSON.stringify(localStorage)).not.toContain('whsec_secret_xyz');
    expect(JSON.stringify(sessionStorage)).not.toContain('whsec_secret_xyz');
    expect(document.cookie).not.toContain('whsec_secret_xyz');

    await userEvent.click(screen.getByRole('button', { name: 'Concluir' }));
    expect(screen.queryByText('whsec_secret_xyz')).not.toBeInTheDocument();

    unmount();
    expect(JSON.stringify(localStorage)).not.toContain('whsec_secret_xyz');
    expect(JSON.stringify(sessionStorage)).not.toContain('whsec_secret_xyz');
  });

  it('lists the deliveries of a webhook', async () => {
    serviceMock.listDeliveries.mockResolvedValue([delivery]);

    renderCard();
    await screen.findByText('https://example.com/hook');

    await userEvent.click(
      screen.getByRole('button', {
        name: 'Entregas do webhook https://example.com/hook',
      }),
    );

    const dialog = await screen.findByRole('dialog', {
      name: 'Entregas do webhook',
    });
    expect(serviceMock.listDeliveries).toHaveBeenCalledWith('t1', 'a1', 'wh-1');
    expect(await within(dialog).findByText('success')).toBeInTheDocument();
    expect(within(dialog).getByText('200')).toBeInTheDocument();
  });

  it('edits a webhook endpoint with PATCH', async () => {
    serviceMock.patch.mockResolvedValue({
      ...endpoint,
      url: 'https://example.com/new-hook',
    });

    renderCard();
    await screen.findByText('https://example.com/hook');

    await userEvent.click(
      screen.getByRole('button', {
        name: 'Editar webhook https://example.com/hook',
      }),
    );
    const dialog = screen.getByRole('dialog', { name: 'Editar webhook' });
    const url = within(dialog).getByLabelText('URL');
    await userEvent.clear(url);
    await userEvent.type(url, 'https://example.com/new-hook');
    await userEvent.click(
      within(dialog).getByRole('button', { name: 'Salvar' }),
    );

    expect(serviceMock.patch).toHaveBeenCalledWith('t1', 'a1', 'wh-1', {
      url: 'https://example.com/new-hook',
      events: ['up', 'join'],
      enabled: true,
    });
    await waitFor(() =>
      expect(screen.queryByRole('dialog', { name: 'Editar webhook' })).toBeNull(),
    );
  });
});
