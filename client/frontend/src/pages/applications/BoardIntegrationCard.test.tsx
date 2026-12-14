import { beforeEach, describe, expect, it, vi } from 'vitest';
import { render, screen, waitFor } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { BoardIntegrationCard } from './BoardIntegrationCard';

const serviceMock = vi.hoisted(() => ({
  list: vi.fn(),
  create: vi.fn(),
  patch: vi.fn(),
  remove: vi.fn(),
  listDeliveries: vi.fn(),
}));
const deviceMock = vi.hoisted(() => ({ listByApp: vi.fn() }));

vi.mock('../../services/boardIntegration', async (importOriginal) => {
  const actual =
    await importOriginal<typeof import('../../services/boardIntegration')>();
  return { ...actual, boardIntegrationService: serviceMock };
});
vi.mock('../../services/device', () => ({ deviceService: deviceMock }));

const device = {
  id: 'd1',
  dev_eui: 'aabb',
  app_id: 'a1',
  join_eui: '0000',
  device_profile_id: 'p1',
  nickname: 'Sensor',
  sensor_type: null,
  telemetry_fields: [],
  created_at: '2026-12-14T10:00:00Z',
  updated_at: '2026-12-14T10:00:00Z',
};

const integration = {
  id: 'bi-1',
  application_id: 'a1',
  kind: 'thingsboard',
  enabled: true,
  config: { base_url: 'https://tb.test', mode: 'device_token' },
  has_credentials: true,
  device_euis: ['aabb'],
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
    deviceMock.listByApp.mockResolvedValue([device]);
  });

  it('creates integration with URL and per-device token', async () => {
    serviceMock.create.mockResolvedValue(integration);
    renderCard();

    expect(await screen.findByText('Nenhuma integração')).toBeTruthy();
    await userEvent.click(
      screen.getByRole('button', { name: 'Conectar ThingsBoard' }),
    );
    await userEvent.type(
      screen.getByLabelText('URL do ThingsBoard'),
      'https://tb.test',
    );
    await userEvent.type(
      screen.getByLabelText('Token do device aabb'),
      'tok-device',
    );
    await userEvent.click(
      screen.getByRole('button', { name: 'Salvar integração' }),
    );

    await waitFor(() =>
      expect(serviceMock.create).toHaveBeenCalledWith('t1', 'a1', {
        kind: 'thingsboard',
        config: { base_url: 'https://tb.test', mode: 'device_token' },
        credentials: { device_tokens: { aabb: 'tok-device' } },
        enabled: true,
      }),
    );
  });

  it('rejects non-http URL', async () => {
    renderCard();
    await userEvent.click(
      await screen.findByRole('button', { name: 'Conectar ThingsBoard' }),
    );
    await userEvent.type(
      screen.getByLabelText('URL do ThingsBoard'),
      'ftp://x',
    );
    await userEvent.click(
      screen.getByRole('button', { name: 'Salvar integração' }),
    );
    expect(
      await screen.findByText('Informe uma URL HTTP(S) válida e alcançável pelo LINX.'),
    ).toBeTruthy();
    expect(serviceMock.create).not.toHaveBeenCalled();
  });

  it('replaces one token without sending the others', async () => {
    serviceMock.list.mockResolvedValue([integration]);
    serviceMock.patch.mockResolvedValue(integration);
    renderCard();

    await userEvent.click(
      await screen.findByRole('button', { name: 'Editar integração' }),
    );
    await userEvent.type(
      screen.getByLabelText('Novo token para aabb'),
      'novo',
    );
    await userEvent.click(
      screen.getByRole('button', { name: 'Salvar integração' }),
    );

    await waitFor(() =>
      expect(serviceMock.patch).toHaveBeenCalledWith(
        't1',
        'a1',
        'bi-1',
        expect.objectContaining({
          credentials: { device_tokens: { aabb: 'novo' } },
        }),
      ),
    );
    expect(
      serviceMock.patch.mock.calls[0][3].credentials.device_tokens,
    ).not.toHaveProperty('ccdd');
  });

  it('removes a token via remove_device_euis', async () => {
    serviceMock.list.mockResolvedValue([integration]);
    serviceMock.patch.mockResolvedValue(integration);
    renderCard();

    await userEvent.click(
      await screen.findByRole('button', { name: 'Editar integração' }),
    );
    await userEvent.click(
      screen.getByRole('button', { name: 'Remover token aabb' }),
    );
    await userEvent.click(
      screen.getByRole('button', { name: 'Salvar integração' }),
    );

    await waitFor(() =>
      expect(serviceMock.patch).toHaveBeenCalledWith(
        't1',
        'a1',
        'bi-1',
        expect.objectContaining({ remove_device_euis: ['aabb'] }),
      ),
    );
  });

  it('toggles enabled with confirmation', async () => {
    serviceMock.list.mockResolvedValue([integration]);
    serviceMock.patch.mockResolvedValue(integration);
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

  it('shows recent deliveries with status and error', async () => {
    serviceMock.list.mockResolvedValue([integration]);
    serviceMock.listDeliveries.mockResolvedValue([
      {
        id: 1,
        integration_id: 'bi-1',
        application_id: 'a1',
        event_id: 'e1',
        event_type: 'up',
        status: 'failed',
        attempts: 2,
        last_status_code: 500,
        last_error: 'HTTP 500',
        next_attempt_at: null,
        created_at: '2026-12-14T10:00:00Z',
        completed_at: null,
      },
    ]);
    renderCard();

    await userEvent.click(
      await screen.findByRole('button', { name: 'Entregas' }),
    );
    expect(await screen.findByText('failed')).toBeTruthy();
    expect(screen.getByText('HTTP 500')).toBeTruthy();
  });
});
