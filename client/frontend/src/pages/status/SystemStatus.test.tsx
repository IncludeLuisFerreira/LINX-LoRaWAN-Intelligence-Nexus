import { render, screen, waitFor } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { afterEach, describe, expect, it, vi } from 'vitest';
import SystemStatus from './SystemStatus';
import { checkAllServices, type ServiceHealth } from '../../services/health';

vi.mock('../../services/health', async (importOriginal) => {
  const actual = await importOriginal<typeof import('../../services/health')>();
  return { ...actual, checkAllServices: vi.fn() };
});

const mockedCheckAll = vi.mocked(checkAllServices);

function health(
  id: string,
  name: string,
  status: ServiceHealth['status'],
  url = `http://${id}/health`,
): ServiceHealth {
  return {
    id,
    name,
    url,
    status,
    latencyMs: status === 'unknown' ? null : 12,
    httpStatus: status === 'unknown' ? null : status === 'up' ? 200 : 503,
    detail: status === 'down' ? 'HTTP 503' : '',
  };
}

const firstCheck = [
  health('saas', 'SaaS Backend', 'up'),
  health('agent', 'Client Agent', 'down'),
  health('chirpstack', 'ChirpStack', 'unknown', ''),
];

const secondCheck = [
  health('saas', 'SaaS Backend', 'down'),
  health('agent', 'Client Agent', 'down'),
  health('chirpstack', 'ChirpStack', 'unknown', ''),
];

afterEach(() => {
  vi.clearAllMocks();
});

describe('SystemStatus', () => {
  it('lists every service with its status after the first check', async () => {
    mockedCheckAll.mockResolvedValueOnce(firstCheck);

    render(<SystemStatus />);

    expect(await screen.findByText('SaaS Backend')).toBeInTheDocument();
    expect(screen.getByText('Client Agent')).toBeInTheDocument();
    expect(screen.getByText('ChirpStack')).toBeInTheDocument();

    expect(screen.getByText('Online')).toBeInTheDocument();
    expect(screen.getByText('Offline')).toBeInTheDocument();
    expect(screen.getByText('Não configurado')).toBeInTheDocument();
    expect(screen.getByText(/1 de 2 serviços online/)).toBeInTheDocument();
  });

  it('re-runs the checks when the user refreshes manually', async () => {
    mockedCheckAll
      .mockResolvedValueOnce(firstCheck)
      .mockResolvedValueOnce(secondCheck);

    const user = userEvent.setup();
    render(<SystemStatus />);

    expect(
      await screen.findByText(/1 de 2 serviços online/),
    ).toBeInTheDocument();

    await user.click(screen.getByRole('button', { name: /Atualizar agora/i }));

    await waitFor(() =>
      expect(screen.getByText(/0 de 2 serviços online/)).toBeInTheDocument(),
    );
    expect(mockedCheckAll).toHaveBeenCalledTimes(2);
  });

  it('keeps the automatic refresh toggle enabled by default', async () => {
    mockedCheckAll.mockResolvedValue(firstCheck);

    render(<SystemStatus />);
    await screen.findByText('SaaS Backend');

    expect(
      screen.getByRole('checkbox', { name: /Atualização automática/i }),
    ).toBeChecked();
  });
});
