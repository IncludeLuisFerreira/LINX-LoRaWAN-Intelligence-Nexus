import { beforeEach, describe, expect, it, vi } from 'vitest';
import { render, screen, waitFor, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { BoardIntegrationCard } from './BoardIntegrationCard';

const serviceMock = vi.hoisted(() => ({
  list: vi.fn(),
  create: vi.fn(),
  rotateToken: vi.fn(),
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
  token_prefix: 'linx_brd_abcd1234',
  created_at: '2026-12-14T10:00:00Z',
  updated_at: '2026-12-14T10:00:00Z',
};

const token = 'linx_brd_created_secret_once';
const rotatedToken = 'linx_brd_rotated_secret';

const writeText = vi.fn<() => Promise<void>>();

function setClipboard(value: unknown) {
  Object.defineProperty(navigator, 'clipboard', {
    configurable: true,
    value,
  });
}

function renderCard() {
  return render(<BoardIntegrationCard tenantId="t1" appId="a1" />);
}

describe('BoardIntegrationCard', () => {
  beforeEach(() => {
    vi.clearAllMocks();
    localStorage.clear();
    sessionStorage.clear();
    writeText.mockReset();
    writeText.mockResolvedValue(undefined);
    setClipboard({ writeText });
    serviceMock.list.mockResolvedValue([]);
  });

  it('empty state offers generating the endpoint and shows URL/token once', async () => {
    serviceMock.create.mockResolvedValue({
      ...integration,
      token,
      endpoint_path: '/ext/telemetry',
    });
    serviceMock.list.mockResolvedValueOnce([]).mockResolvedValue([integration]);

    renderCard();

    expect(await screen.findByText('Nenhum endpoint gerado')).toBeTruthy();
    await userEvent.click(
      screen.getByRole('button', { name: 'Gerar endpoint' }),
    );

    await waitFor(() =>
      expect(serviceMock.create).toHaveBeenCalledWith('t1', 'a1', {
        kind: 'thingsboard',
      }),
    );

    const dialog = await screen.findByRole('dialog', {
      name: 'Endpoint de leitura gerado',
    });
    expect(within(dialog).getByText(token)).toBeInTheDocument();
    expect(
      within(dialog).getByText(`${window.location.origin}/ext/telemetry`),
    ).toBeInTheDocument();

    await userEvent.click(
      within(dialog).getByRole('button', { name: 'Copiar token do endpoint' }),
    );
    expect(writeText).toHaveBeenCalledWith(token);

    await userEvent.click(
      within(dialog).getByRole('button', {
        name: 'Copiar URL do endpoint gerado',
      }),
    );
    expect(writeText).toHaveBeenCalledWith(
      `${window.location.origin}/ext/telemetry`,
    );
  });

  it('does not re-show the token after closing the reveal or remounting', async () => {
    serviceMock.create.mockResolvedValue({
      ...integration,
      token,
      endpoint_path: '/ext/telemetry',
    });
    serviceMock.list.mockResolvedValueOnce([]).mockResolvedValue([integration]);

    const { unmount } = renderCard();
    await screen.findByText('Nenhum endpoint gerado');
    await userEvent.click(
      screen.getByRole('button', { name: 'Gerar endpoint' }),
    );

    const dialog = await screen.findByRole('dialog', {
      name: 'Endpoint de leitura gerado',
    });
    expect(within(dialog).getByText(token)).toBeInTheDocument();

    await userEvent.click(
      within(dialog).getByRole('button', { name: 'Concluir' }),
    );
    expect(screen.queryByText(token)).not.toBeInTheDocument();
    expect(JSON.stringify(localStorage)).not.toContain(token);
    expect(JSON.stringify(sessionStorage)).not.toContain(token);

    unmount();
    renderCard();
    expect(await screen.findByText('Endpoint de leitura')).toBeInTheDocument();
    expect(screen.queryByText(token)).not.toBeInTheDocument();
  });

  it('lists the endpoint without ever showing a token', async () => {
    serviceMock.list.mockResolvedValue([integration]);
    renderCard();

    expect(await screen.findByText('habilitada')).toBeInTheDocument();
    expect(
      screen.getByText(`${window.location.origin}/ext/telemetry`),
    ).toBeInTheDocument();
    expect(screen.getByText('linx_brd_abcd1234')).toBeInTheDocument();
    expect(screen.queryByText(/linx_brd_.*secret/)).not.toBeInTheDocument();
    expect(
      screen.queryByRole('button', { name: /Copiar token/ }),
    ).not.toBeInTheDocument();
  });

  it('copy URL action copies the public endpoint URL', async () => {
    serviceMock.list.mockResolvedValue([integration]);
    renderCard();

    await userEvent.click(
      await screen.findByRole('button', {
        name: 'Copiar URL do endpoint',
      }),
    );

    expect(writeText).toHaveBeenCalledWith(
      `${window.location.origin}/ext/telemetry`,
    );
  });

  it('rotates the token and replaces the displayed token', async () => {
    serviceMock.list.mockResolvedValue([integration]);
    serviceMock.rotateToken.mockResolvedValue({
      token: rotatedToken,
      token_prefix: 'linx_brd_rotated',
      endpoint_path: '/ext/telemetry',
    });
    renderCard();

    await userEvent.click(
      await screen.findByRole('button', { name: 'Rotacionar' }),
    );
    const confirm = screen.getByRole('dialog', {
      name: 'Rotacionar credencial',
    });
    await userEvent.click(
      within(confirm).getByRole('button', { name: 'Rotacionar' }),
    );

    await waitFor(() =>
      expect(serviceMock.rotateToken).toHaveBeenCalledWith('t1', 'a1', 'bi-1'),
    );

    const dialog = await screen.findByRole('dialog', {
      name: 'Credencial rotacionada',
    });
    expect(within(dialog).getByText(rotatedToken)).toBeInTheDocument();
    expect(within(dialog).queryByText(token)).not.toBeInTheDocument();
  });

  it('generates a credential when an integration shell has no token prefix', async () => {
    serviceMock.list.mockResolvedValue([
      { ...integration, token_prefix: null },
    ]);
    serviceMock.rotateToken.mockResolvedValue({
      token,
      token_prefix: 'linx_brd_abcd1234',
      endpoint_path: '/ext/telemetry',
    });
    renderCard();

    await userEvent.click(
      await screen.findByRole('button', { name: 'Gerar endpoint' }),
    );

    await waitFor(() =>
      expect(serviceMock.rotateToken).toHaveBeenCalledWith('t1', 'a1', 'bi-1'),
    );
    expect(await screen.findByText(token)).toBeInTheDocument();
  });

  it('toggles enabled with confirmation when disabling', async () => {
    serviceMock.list.mockResolvedValue([integration]);
    serviceMock.patch.mockResolvedValue({ ...integration, enabled: false });
    renderCard();

    await userEvent.click(
      await screen.findByRole('button', { name: 'Desabilitar' }),
    );
    const confirm = screen.getByRole('dialog', {
      name: 'Desabilitar integração',
    });
    await userEvent.click(
      within(confirm).getByRole('button', { name: 'Desabilitar' }),
    );

    await waitFor(() =>
      expect(serviceMock.patch).toHaveBeenCalledWith('t1', 'a1', 'bi-1', {
        enabled: false,
      }),
    );
  });

  it('enables directly without confirmation', async () => {
    serviceMock.list.mockResolvedValue([{ ...integration, enabled: false }]);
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
    const confirm = screen.getByRole('dialog', {
      name: 'Excluir integração',
    });
    await userEvent.click(
      within(confirm).getByRole('button', { name: 'Excluir' }),
    );

    await waitFor(() =>
      expect(serviceMock.remove).toHaveBeenCalledWith('t1', 'a1', 'bi-1'),
    );
  });

  it('shows rotate failure inside the open confirmation dialog', async () => {
    serviceMock.list.mockResolvedValue([integration]);
    serviceMock.rotateToken.mockRejectedValue(
      new Error('Falha ao rotacionar credencial'),
    );
    renderCard();

    await userEvent.click(
      await screen.findByRole('button', { name: 'Rotacionar' }),
    );
    const confirm = screen.getByRole('dialog', {
      name: 'Rotacionar credencial',
    });
    await userEvent.click(
      within(confirm).getByRole('button', { name: 'Rotacionar' }),
    );

    expect(
      await within(confirm).findByText('Falha ao rotacionar credencial'),
    ).toBeInTheDocument();
  });

  it('shows disable failure inside the open confirmation dialog', async () => {
    serviceMock.list.mockResolvedValue([integration]);
    serviceMock.patch.mockRejectedValue(new Error('Falha ao desabilitar'));
    renderCard();

    await userEvent.click(
      await screen.findByRole('button', { name: 'Desabilitar' }),
    );
    const confirm = screen.getByRole('dialog', {
      name: 'Desabilitar integração',
    });
    await userEvent.click(
      within(confirm).getByRole('button', { name: 'Desabilitar' }),
    );

    expect(
      await within(confirm).findByText('Falha ao desabilitar'),
    ).toBeInTheDocument();
  });

  it('shows delete failure inside the open confirmation dialog', async () => {
    serviceMock.list.mockResolvedValue([integration]);
    serviceMock.remove.mockRejectedValue(new Error('Falha ao excluir'));
    renderCard();

    await userEvent.click(
      await screen.findByRole('button', { name: 'Excluir integração' }),
    );
    const confirm = screen.getByRole('dialog', {
      name: 'Excluir integração',
    });
    await userEvent.click(
      within(confirm).getByRole('button', { name: 'Excluir' }),
    );

    expect(
      await within(confirm).findByText('Falha ao excluir'),
    ).toBeInTheDocument();
  });

  it('shows service error messages through getErrorMessage', async () => {
    serviceMock.list.mockResolvedValue([]);
    serviceMock.create.mockRejectedValue(new Error('Integração já existe'));
    renderCard();

    await userEvent.click(
      await screen.findByRole('button', { name: 'Gerar endpoint' }),
    );

    expect(await screen.findByText('Integração já existe')).toBeInTheDocument();
  });

  it('does not show outbound actions or deliveries', async () => {
    serviceMock.list.mockResolvedValue([integration]);
    renderCard();

    expect(await screen.findByText('habilitada')).toBeTruthy();
    expect(screen.queryByRole('button', { name: 'Entregas' })).toBeNull();
    expect(
      screen.queryByRole('button', { name: 'Editar integração' }),
    ).toBeNull();
  });
});
