import { beforeEach, describe, expect, it, vi } from 'vitest';
import { render, screen, waitFor, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { NetworkConnectionsCard } from './NetworkConnectionsCard';

const serviceMock = vi.hoisted(() => ({
  list: vi.fn(),
  create: vi.fn(),
  remove: vi.fn(),
  rotateIngestToken: vi.fn(),
}));

vi.mock('../../services/networkConnection', async (importOriginal) => {
  const actual =
    await importOriginal<
      typeof import('../../services/networkConnection')
    >();
  return { ...actual, networkConnectionService: serviceMock };
});

const connection = {
  id: 'conn-1',
  tenant_id: 't1',
  app_id: 'a1',
  name: 'TTN Europa',
  provider_type: 'ttn' as const,
  status: 'active',
  is_default: true,
  created_at: '2026-12-12T10:00:00Z',
  config: {
    base_url: 'https://ttn',
    api_key: '***',
    application_id: 'app',
  },
};

function renderCard() {
  return render(<NetworkConnectionsCard tenantId="t1" appId="a1" />);
}

describe('NetworkConnectionsCard', () => {
  beforeEach(() => {
    vi.clearAllMocks();
    localStorage.clear();
    sessionStorage.clear();
    serviceMock.list.mockResolvedValue([connection]);
  });

  it('lists connections with masked config', async () => {
    renderCard();

    expect(await screen.findByText('TTN Europa')).toBeInTheDocument();
    expect(screen.getByText('ttn')).toBeInTheDocument();
    expect(screen.getByText(/api_key: \*\*\*/)).toBeInTheDocument();
    expect(screen.getAllByText('Padrão').length).toBeGreaterThan(0);
    expect(serviceMock.list).toHaveBeenCalledWith('t1', 'a1');
  });

  it('creates a connection and shows the token once without persisting it', async () => {
    serviceMock.list.mockResolvedValue([]);
    serviceMock.create.mockResolvedValue({
      ...connection,
      ingest_token: 'linx_ingest_secret_123',
    });

    renderCard();
    await screen.findByText('Nenhuma conexão de rede');

    await userEvent.click(
      screen.getByRole('button', { name: 'Nova conexão' }),
    );
    const dialog = screen.getByRole('dialog', { name: 'Nova conexão' });

    await userEvent.type(within(dialog).getByLabelText('Nome'), 'TTN');
    await userEvent.selectOptions(
      within(dialog).getByRole('combobox', { name: 'Provedor' }),
      'ttn',
    );
    await userEvent.type(
      within(dialog).getByLabelText('URL base'),
      'https://ttn',
    );
    await userEvent.type(
      within(dialog).getByLabelText('API key'),
      'secret',
    );
    await userEvent.type(
      within(dialog).getByLabelText('Application ID'),
      'app',
    );
    await userEvent.click(
      within(dialog).getByRole('button', { name: 'Criar conexão' }),
    );

    expect(serviceMock.create).toHaveBeenCalledWith('t1', 'a1', {
      name: 'TTN',
      provider_type: 'ttn',
      is_default: true,
      config: {
        base_url: 'https://ttn',
        api_key: 'secret',
        application_id: 'app',
        frequency_plan_id: 'AU_915_928_FSB_2',
        lorawan_version: '1.0.3',
        lorawan_phy_version: '1.0.3-a',
      },
    });
    expect(
      await screen.findByText('linx_ingest_secret_123'),
    ).toBeInTheDocument();

    expect(JSON.stringify(localStorage)).not.toContain(
      'linx_ingest_secret_123',
    );
    expect(JSON.stringify(sessionStorage)).not.toContain(
      'linx_ingest_secret_123',
    );
    expect(document.cookie).not.toContain('linx_ingest_secret_123');

    await userEvent.click(screen.getByRole('button', { name: 'Concluir' }));
    expect(
      screen.queryByText('linx_ingest_secret_123'),
    ).not.toBeInTheDocument();
  });

  it('rotates the ingest token and shows it once', async () => {
    serviceMock.rotateIngestToken.mockResolvedValue({
      ...connection,
      ingest_token: 'linx_ingest_rotated_456',
    });

    renderCard();
    await screen.findByText('TTN Europa');

    await userEvent.click(
      screen.getByRole('button', {
        name: 'Rotacionar token TTN Europa',
      }),
    );
    const dialog = screen.getByRole('dialog', { name: 'Rotacionar token' });
    await userEvent.click(
      within(dialog).getByRole('button', { name: 'Rotacionar' }),
    );

    expect(serviceMock.rotateIngestToken).toHaveBeenCalledWith(
      't1',
      'a1',
      'conn-1',
    );
    expect(
      await screen.findByText('linx_ingest_rotated_456'),
    ).toBeInTheDocument();
  });

  it('asks for confirmation before deleting', async () => {
    serviceMock.remove.mockResolvedValue(undefined);

    renderCard();
    await screen.findByText('TTN Europa');

    await userEvent.click(
      screen.getByRole('button', { name: 'Excluir conexão TTN Europa' }),
    );
    const dialog = screen.getByRole('dialog', { name: 'Excluir conexão' });
    await userEvent.click(
      within(dialog).getByRole('button', { name: 'Excluir' }),
    );

    expect(serviceMock.remove).toHaveBeenCalledWith('t1', 'a1', 'conn-1');
    await waitFor(() =>
      expect(serviceMock.list).toHaveBeenCalledTimes(2),
    );
  });
});
