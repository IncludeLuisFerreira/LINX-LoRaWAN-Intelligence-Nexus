import { act, render, screen } from '@testing-library/react';
import type { InternalAxiosRequestConfig } from 'axios';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { Topbar } from './Topbar';
import { api, setBackendOnline } from '../../services/api';
import { requestError, responseWith } from '../../test/axiosHelpers';

vi.mock('../../contexts/AuthContext', () => ({
  useAuth: () => ({ signOut: vi.fn() }),
}));

describe('Topbar offline badge', () => {
  afterEach(() => {
    setBackendOnline(true);
    vi.clearAllMocks();
  });

  it('keeps an empty live region mounted while online', () => {
    setBackendOnline(true);
    render(<Topbar onMenuClick={vi.fn()} />);

    expect(screen.queryByText('Offline')).not.toBeInTheDocument();
    // A região viva existe desde o primeiro render para que o anúncio da
    // transição para offline funcione em leitores de tela.
    expect(screen.getByRole('status')).toBeEmptyDOMElement();
  });

  it('renders the badge when offline and hides it after recovery', () => {
    setBackendOnline(false);
    render(<Topbar onMenuClick={vi.fn()} />);

    expect(screen.getByRole('status')).toHaveTextContent('Offline');

    act(() => setBackendOnline(true));
    expect(screen.queryByText('Offline')).not.toBeInTheDocument();
  });

  it('shows the badge after a 5xx and hides it after a successful request', async () => {
    render(<Topbar onMenuClick={vi.fn()} />);
    expect(screen.queryByText('Offline')).not.toBeInTheDocument();

    const failing = vi.fn(async (config: InternalAxiosRequestConfig) => {
      throw requestError(config, 503);
    });
    await act(async () => {
      await expect(
        api.get('/offline-5xx', { adapter: failing }),
      ).rejects.toMatchObject({ response: { status: 503 } });
    });
    expect(screen.getByRole('status')).toHaveTextContent('Offline');

    const recovering = vi.fn(async (config: InternalAxiosRequestConfig) =>
      responseWith(config, 200, { ok: true }),
    );
    await act(async () => {
      await api.get('/online', { adapter: recovering });
    });
    expect(screen.queryByText('Offline')).not.toBeInTheDocument();
  });

  it('shows the badge after a timeout and hides it after recovery', async () => {
    render(<Topbar onMenuClick={vi.fn()} />);

    const timingOut = vi.fn(async (config: InternalAxiosRequestConfig) => {
      throw requestError(config, undefined, 'ECONNABORTED');
    });
    await act(async () => {
      await expect(
        api.get('/offline-timeout', { adapter: timingOut }),
      ).rejects.toMatchObject({ code: 'ECONNABORTED' });
    });
    expect(screen.getByRole('status')).toHaveTextContent('Offline');

    const recovering = vi.fn(async (config: InternalAxiosRequestConfig) =>
      responseWith(config, 200, {}),
    );
    await act(async () => {
      await api.get('/online', { adapter: recovering });
    });
    expect(screen.queryByText('Offline')).not.toBeInTheDocument();
  });

  it('does not let a canceled in-flight request flip the badge', async () => {
    render(<Topbar onMenuClick={vi.fn()} />);

    const canceled = vi.fn(async (config: InternalAxiosRequestConfig) => {
      throw requestError(config, undefined, 'ERR_CANCELED');
    });
    await act(async () => {
      await expect(
        api.get('/canceled', { adapter: canceled }),
      ).rejects.toMatchObject({ code: 'ERR_CANCELED' });
    });

    expect(screen.queryByText('Offline')).not.toBeInTheDocument();
  });

  it('hides the badge when a 4xx response proves the backend is back', async () => {
    render(<Topbar onMenuClick={vi.fn()} />);

    const failing = vi.fn(async (config: InternalAxiosRequestConfig) => {
      throw requestError(config, 503);
    });
    await act(async () => {
      await expect(
        api.get('/offline-5xx', { adapter: failing }),
      ).rejects.toMatchObject({ response: { status: 503 } });
    });
    expect(screen.getByRole('status')).toHaveTextContent('Offline');

    const invalid = vi.fn(async (config: InternalAxiosRequestConfig) => {
      throw requestError(config, 422);
    });
    await act(async () => {
      await expect(
        api.get('/invalid', { adapter: invalid }),
      ).rejects.toMatchObject({ response: { status: 422 } });
    });

    expect(screen.queryByText('Offline')).not.toBeInTheDocument();
    expect(screen.getByRole('status')).toBeEmptyDOMElement();
  });
});
