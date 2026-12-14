import { beforeEach, describe, expect, it, vi } from 'vitest';
import { render, screen, waitFor } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { BoardIntegrationCard } from './BoardIntegrationCard';

const serviceMock = vi.hoisted(() => ({
  list: vi.fn(),
  create: vi.fn(),
  patch: vi.fn(),
  remove: vi.fn(),
}));

vi.mock('../../services/boardIntegration', async (importOriginal) => {
  const actual =
    await importOriginal<typeof import('../../services/boardIntegration')>();
  return { ...actual, boardIntegrationService: serviceMock };
});

const integration = {
  id: 'bi-1',
  application_id: 'a1',
  kind: 'thingsboard',
  enabled: true,
  config: {},
  created_at: '2026-12-14T10:00:00Z',
  updated_at: '2026-12-14T10:00:00Z',
};

function renderCard() {
  return render(<BoardIntegrationCard tenantId="t1" appId="a1" />);
}

describe('BoardIntegrationCard', () => {
  beforeEach(() => {
    vi.clearAllMocks();
    serviceMock.list.mockResolvedValue([]);
  });

  it('creates the ThingsBoard integration shell', async () => {
    serviceMock.create.mockResolvedValue(integration);
    renderCard();

    expect(await screen.findByText('Nenhuma integração')).toBeTruthy();
    await userEvent.click(
      screen.getByRole('button', { name: 'Conectar ThingsBoard' }),
    );

    await waitFor(() =>
      expect(serviceMock.create).toHaveBeenCalledWith('t1', 'a1', {
        kind: 'thingsboard',
      }),
    );
  });

  it('toggles enabled with confirmation when disabling', async () => {
    serviceMock.list.mockResolvedValue([integration]);
    serviceMock.patch.mockResolvedValue({ ...integration, enabled: false });
    renderCard();

    await userEvent.click(
      await screen.findByRole('button', { name: 'Desabilitar' }),
    );
    const confirmButtons = screen.getAllByRole('button', {
      name: 'Desabilitar',
    });
    await userEvent.click(confirmButtons[confirmButtons.length - 1]);

    await waitFor(() =>
      expect(serviceMock.patch).toHaveBeenCalledWith('t1', 'a1', 'bi-1', {
        enabled: false,
      }),
    );
  });

  it('enables directly without confirmation', async () => {
    serviceMock.list.mockResolvedValue([
      { ...integration, enabled: false },
    ]);
    serviceMock.patch.mockResolvedValue(integration);
    renderCard();

    await userEvent.click(
      await screen.findByRole('button', { name: 'Habilitar' }),
    );

    await waitFor(() =>
      expect(serviceMock.patch).toHaveBeenCalledWith('t1', 'a1', 'bi-1', {
        enabled: true,
      }),
    );
  });

  it('deletes integration after confirmation', async () => {
    serviceMock.list.mockResolvedValue([integration]);
    serviceMock.remove.mockResolvedValue(undefined);
    renderCard();

    await userEvent.click(
      await screen.findByRole('button', { name: 'Excluir integração' }),
    );
    await userEvent.click(
      screen.getByRole('button', { name: 'Excluir' }),
    );

    await waitFor(() =>
      expect(serviceMock.remove).toHaveBeenCalledWith('t1', 'a1', 'bi-1'),
    );
  });

  it('does not show outbound actions or deliveries', async () => {
    serviceMock.list.mockResolvedValue([integration]);
    renderCard();

    expect(await screen.findByText('habilitada')).toBeTruthy();
    expect(
      screen.queryByRole('button', { name: 'Entregas' }),
    ).toBeNull();
    expect(
      screen.queryByRole('button', { name: 'Editar integração' }),
    ).toBeNull();
  });
});
