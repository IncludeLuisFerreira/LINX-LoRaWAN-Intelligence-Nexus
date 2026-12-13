// @vitest-environment jsdom
import { StrictMode, type ReactNode } from 'react';
import { act, cleanup, renderHook, waitFor } from '@testing-library/react';
import {
  AxiosError,
  type AxiosResponse,
  type InternalAxiosRequestConfig,
} from 'axios';
import { MemoryRouter } from 'react-router-dom';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { AuthProvider, useAuth } from './AuthContext';
import {
  api,
  clearAccessToken,
  getAccessToken,
  setUnauthorizedHandler,
} from '../services/api';

const authService = vi.hoisted(() => ({
  login: vi.fn(),
  logout: vi.fn(),
  buildAuth0LogoutUrl: vi.fn((): string | null => null),
  clearLoginRedirect: vi.fn(),
}));
const apiService = vi.hoisted(() => ({
  refreshAccessToken: vi.fn(),
  lastSubscriptionCleanup: null as (() => void) | null,
}));
const authChannel = vi.hoisted(() => ({
  subscribe: vi.fn(),
  broadcastLogout: vi.fn(),
  capturedOnLogout: null as (() => void) | null,
}));

vi.mock('../services/auth', () => ({
  login: authService.login,
  logout: authService.logout,
  buildAuth0LogoutUrl: authService.buildAuth0LogoutUrl,
  clearLoginRedirect: authService.clearLoginRedirect,
}));
vi.mock('../services/authChannel', () => ({
  subscribeAuthChannel: authChannel.subscribe,
  broadcastLogout: authChannel.broadcastLogout,
}));
vi.mock('../services/api', async (importOriginal) => {
  const actual = await importOriginal<typeof import('../services/api')>();
  return {
    ...actual,
    refreshAccessToken: apiService.refreshAccessToken,
    subscribeAccessToken: (listener: () => void) => {
      const cleanup = vi.fn(actual.subscribeAccessToken(listener));
      apiService.lastSubscriptionCleanup = cleanup;
      return cleanup;
    },
  };
});

function wrapper({ children }: { children: ReactNode }) {
  return (
    <MemoryRouter>
      <AuthProvider>{children}</AuthProvider>
    </MemoryRouter>
  );
}

async function renderAuth() {
  const rendered = renderHook(() => useAuth(), { wrapper });
  await waitFor(() =>
    expect(rendered.result.current.isInitializing).toBe(false),
  );
  return rendered;
}

function makeAccessToken(expOffsetSeconds = 3600): string {
  const encode = (value: object) =>
    btoa(JSON.stringify(value))
      .replace(/\+/g, '-')
      .replace(/\//g, '_')
      .replace(/=+$/, '');

  return [
    encode({ alg: 'none', typ: 'JWT' }),
    encode({
      sub: 'user-1',
      email: 'user@example.com',
      permissions: ['user:read'],
      exp: Math.floor(Date.now() / 1000) + expOffsetSeconds,
    }),
    'signature',
  ].join('.');
}

function responseWith(
  config: InternalAxiosRequestConfig,
  status: number,
  data: unknown,
): AxiosResponse {
  return { data, status, statusText: String(status), headers: {}, config };
}

function requestError(
  config: InternalAxiosRequestConfig,
  status: number,
): AxiosError {
  return new AxiosError(
    `Request failed with status code ${status}`,
    'ERR_BAD_RESPONSE',
    config,
    undefined,
    responseWith(config, status, {}),
  );
}

describe('AuthContext', () => {
  beforeEach(() => {
    authService.login.mockReset();
    authService.logout.mockReset();
    authService.logout.mockResolvedValue(undefined);
    authService.buildAuth0LogoutUrl.mockReset();
    authService.buildAuth0LogoutUrl.mockReturnValue(null);
    authService.clearLoginRedirect.mockReset();
    authChannel.subscribe.mockReset();
    authChannel.subscribe.mockImplementation((onLogout: () => void) => {
      authChannel.capturedOnLogout = onLogout;
      return vi.fn();
    });
    authChannel.broadcastLogout.mockReset();
    authChannel.capturedOnLogout = null;
    apiService.refreshAccessToken.mockReset();
    apiService.refreshAccessToken.mockRejectedValue(
      new Error('no refresh cookie'),
    );
    clearAccessToken();
    window.history.replaceState({}, '', '/');
  });

  afterEach(() => {
    cleanup();
    setUnauthorizedHandler(null);
    clearAccessToken();
    window.history.replaceState({}, '', '/');
  });

  it('popula accessToken e isAuthenticated após o login', async () => {
    const token = makeAccessToken();
    authService.login.mockResolvedValue({ access_token: token });
    const { result } = await renderAuth();

    expect(result.current.accessToken).toBeNull();
    expect(result.current.isAuthenticated).toBe(false);

    await act(async () => {
      await result.current.login('user@example.com', 'secret');
    });

    expect(authService.login).toHaveBeenCalledWith(
      'user@example.com',
      'secret',
    );
    expect(result.current.accessToken).toBe(token);
    expect(result.current.isAuthenticated).toBe(true);
    expect(getAccessToken()).toBe(token);
  });

  it('expõe userId e email a partir das claims do JWT', async () => {
    authService.login.mockResolvedValue({ access_token: makeAccessToken() });
    const { result } = await renderAuth();

    expect(result.current.userId).toBeNull();
    expect(result.current.email).toBeNull();

    await act(async () => {
      await result.current.login('user@example.com', 'secret');
    });

    expect(result.current.userId).toBe('user-1');
    expect(result.current.email).toBe('user@example.com');
    expect(result.current.permissions).toEqual(['user:read']);
  });

  it('mantém accessToken nulo quando o login falha', async () => {
    authService.login.mockRejectedValue(new Error('Invalid credentials'));
    const { result } = await renderAuth();

    await act(async () => {
      await expect(
        result.current.login('user@example.com', 'wrong'),
      ).rejects.toThrow('Invalid credentials');
    });

    expect(result.current.accessToken).toBeNull();
    expect(result.current.isAuthenticated).toBe(false);
    expect(result.current.userId).toBeNull();
    expect(getAccessToken()).toBeNull();
  });

  it('logout limpa o estado e o token em memória', async () => {
    authService.login.mockResolvedValue({ access_token: makeAccessToken() });
    const { result } = await renderAuth();

    await act(async () => {
      await result.current.login('user@example.com', 'secret');
    });

    act(() => {
      result.current.logout();
    });

    expect(authService.logout).toHaveBeenCalledTimes(1);
    // O throttle do redirect de login não pode continuar bloqueado.
    expect(authService.clearLoginRedirect).toHaveBeenCalledTimes(1);
    expect(authChannel.broadcastLogout).toHaveBeenCalledTimes(1);
    expect(result.current.accessToken).toBeNull();
    expect(result.current.isAuthenticated).toBe(false);
    expect(result.current.userId).toBeNull();
    expect(getAccessToken()).toBeNull();
  });

  it('receber logout de outra aba limpa o estado sem re-POST nem re-broadcast', async () => {
    authService.login.mockResolvedValue({ access_token: makeAccessToken() });
    const { result } = await renderAuth();

    await act(async () => {
      await result.current.login('user@example.com', 'secret');
    });
    expect(result.current.isAuthenticated).toBe(true);
    const onLogout = authChannel.capturedOnLogout;
    expect(onLogout).not.toBeNull();

    act(() => {
      onLogout?.();
    });

    expect(result.current.accessToken).toBeNull();
    expect(result.current.isAuthenticated).toBe(false);
    expect(getAccessToken()).toBeNull();
    expect(authService.logout).not.toHaveBeenCalled();
    expect(authChannel.broadcastLogout).not.toHaveBeenCalled();
  });

  it('signOut encerra o SSO do Auth0 após limpar a sessão local', async () => {
    const assign = vi.fn();
    const originalLocation = window.location;
    Object.defineProperty(window, 'location', {
      configurable: true,
      value: {
        origin: 'http://localhost:3000',
        pathname: '/tenants',
        search: '',
        hash: '',
        assign,
        replace: vi.fn(),
      },
    });
    const logoutUrl = 'https://tenant.us.auth0.com/v2/logout?client_id=spa';
    authService.buildAuth0LogoutUrl.mockReturnValue(logoutUrl);

    try {
      authService.login.mockResolvedValue({ access_token: makeAccessToken() });
      const { result } = await renderAuth();

      await act(async () => {
        await result.current.login('user@example.com', 'secret');
      });

      await act(async () => {
        result.current.signOut();
      });

      await waitFor(() => expect(assign).toHaveBeenCalledWith(logoutUrl));
      expect(authService.buildAuth0LogoutUrl).toHaveBeenCalledWith(
        'http://localhost:3000/login',
      );
      expect(authService.logout).toHaveBeenCalledTimes(1);
      expect(result.current.accessToken).toBeNull();
      expect(getAccessToken()).toBeNull();
    } finally {
      Object.defineProperty(window, 'location', {
        configurable: true,
        value: originalLocation,
      });
    }
  });

  it('aguarda o logout pendente antes de um novo login', async () => {
    let resolveLogout!: () => void;
    authService.logout.mockReturnValue(
      new Promise<void>((resolve) => {
        resolveLogout = resolve;
      }),
    );
    const token = makeAccessToken();
    authService.login.mockResolvedValue({ access_token: token });
    const { result } = await renderAuth();

    act(() => {
      result.current.logout();
    });

    let loginPromise!: Promise<unknown>;
    act(() => {
      loginPromise = result.current.login('user@example.com', 'secret');
    });
    await Promise.resolve();

    // O login só pode ir ao backend depois que o logout antigo terminar;
    // caso contrário o POST /auth/logout apagaria o cookie recém-emitido.
    expect(authService.login).not.toHaveBeenCalled();

    await act(async () => {
      resolveLogout();
      await loginPromise;
    });

    expect(authService.login).toHaveBeenCalledTimes(1);
    expect(result.current.accessToken).toBe(token);
    expect(getAccessToken()).toBe(token);
  });

  it('restaura a sessão via refresh na montagem', async () => {
    // O refresh real aplica o token na fonte única; um mock que só resolve o
    // valor não atualizaria o store observado pelo AuthContext.
    const actual =
      await vi.importActual<typeof import('../services/api')>(
        '../services/api',
      );
    apiService.refreshAccessToken.mockImplementation(actual.refreshAccessToken);

    const originalAdapter = actual.api.defaults.adapter;
    const token = makeAccessToken();
    actual.api.defaults.adapter = (async (config) =>
      responseWith(config, 200, {
        access_token: token,
        token_type: 'bearer',
        expires_in: 60,
      })) as typeof actual.api.defaults.adapter;

    try {
      const { result } = renderHook(() => useAuth(), { wrapper });

      expect(result.current.isInitializing).toBe(true);
      expect(result.current.accessToken).toBeNull();

      await waitFor(() => expect(result.current.isInitializing).toBe(false));

      expect(apiService.refreshAccessToken).toHaveBeenCalledTimes(1);
      expect(result.current.accessToken).toBe(token);
      expect(result.current.isAuthenticated).toBe(true);
      expect(result.current.userId).toBe('user-1');
      expect(result.current.email).toBe('user@example.com');
    } finally {
      actual.api.defaults.adapter = originalAdapter;
      actual.clearAccessToken();
    }
  });

  it('permanece deslogado quando o refresh inicial falha', async () => {
    const { result } = renderHook(() => useAuth(), { wrapper });

    await waitFor(() => expect(result.current.isInitializing).toBe(false));

    expect(result.current.accessToken).toBeNull();
    expect(result.current.isAuthenticated).toBe(false);
    expect(result.current.userId).toBeNull();
    expect(result.current.email).toBeNull();
  });

  it.each(['/login', '/auth/callback'])(
    'não dispara o refresh inicial na rota pública %s',
    async (pathname) => {
      window.history.replaceState({}, '', pathname);

      const { result } = renderHook(() => useAuth(), { wrapper });

      await waitFor(() => expect(result.current.isInitializing).toBe(false));

      expect(apiService.refreshAccessToken).not.toHaveBeenCalled();
      expect(result.current.accessToken).toBeNull();
    },
  );

  it('finaliza isInitializing no timeout do refresh e não trava a fila', async () => {
    const actual =
      await vi.importActual<typeof import('../services/api')>(
        '../services/api',
      );
    apiService.refreshAccessToken.mockImplementation(actual.refreshAccessToken);

    const originalAdapter = actual.api.defaults.adapter;
    const freshToken = makeAccessToken();
    let calls = 0;
    actual.api.defaults.adapter = ((config) => {
      calls += 1;
      if (calls === 1) {
        return new Promise((_, reject) => {
          config.signal?.addEventListener?.(
            'abort',
            () => reject(new AxiosError('canceled', 'ERR_CANCELED', config)),
            { once: true },
          );
        });
      }
      return Promise.resolve(
        responseWith(config, 200, { access_token: freshToken }),
      );
    }) as typeof actual.api.defaults.adapter;

    vi.useFakeTimers();
    try {
      const { result } = renderHook(() => useAuth(), { wrapper });
      expect(result.current.isInitializing).toBe(true);

      await act(async () => {
        await vi.advanceTimersByTimeAsync(actual.REFRESH_TIMEOUT_MS);
      });

      expect(result.current.isInitializing).toBe(false);
      expect(result.current.accessToken).toBeNull();

      // O single-flight foi liberado: uma nova tentativa não fica presa.
      await act(async () => {
        const token = await actual.refreshAccessToken();
        expect(token).toBe(freshToken);
      });
      expect(calls).toBe(2);
    } finally {
      actual.api.defaults.adapter = originalAdapter;
      vi.useRealTimers();
    }
  });

  it('não duplica o POST de refresh no double-mount do StrictMode', async () => {
    const actual =
      await vi.importActual<typeof import('../services/api')>(
        '../services/api',
      );
    apiService.refreshAccessToken.mockImplementation(actual.refreshAccessToken);

    const originalAdapter = actual.api.defaults.adapter;
    const token = makeAccessToken();
    let refreshCalls = 0;
    actual.api.defaults.adapter = (async (config) => {
      if (config.url === '/auth/refresh') {
        refreshCalls += 1;
        return {
          data: { access_token: token, token_type: 'bearer', expires_in: 60 },
          status: 200,
          statusText: 'OK',
          headers: {},
          config,
        };
      }
      throw new Error(`unexpected request: ${config.url}`);
    }) as typeof actual.api.defaults.adapter;

    try {
      function strictWrapper({ children }: { children: ReactNode }) {
        return (
          <StrictMode>
            <MemoryRouter>
              <AuthProvider>{children}</AuthProvider>
            </MemoryRouter>
          </StrictMode>
        );
      }

      const { result } = renderHook(() => useAuth(), {
        wrapper: strictWrapper,
      });

      await waitFor(() => expect(result.current.isInitializing).toBe(false));

      expect(refreshCalls).toBe(1);
      expect(result.current.accessToken).toBe(token);
    } finally {
      actual.api.defaults.adapter = originalAdapter;
      actual.clearAccessToken();
    }
  });

  it('sincroniza com o estado React o token renovado pelo interceptor', async () => {
    const actual =
      await vi.importActual<typeof import('../services/api')>(
        '../services/api',
      );
    apiService.refreshAccessToken.mockImplementation(actual.refreshAccessToken);

    const originalAdapter = actual.api.defaults.adapter;
    const expiredToken = makeAccessToken(-60);
    const freshToken = makeAccessToken();
    let refreshCalls = 0;

    actual.api.defaults.adapter = (async (config) => {
      if (config.url === '/auth/refresh') {
        refreshCalls += 1;
        // A primeira tentativa (mount) não tem sessão; a segunda renova.
        if (refreshCalls === 1) throw requestError(config, 401);
        return responseWith(config, 200, {
          access_token: freshToken,
          token_type: 'bearer',
          expires_in: 900,
        });
      }
      if (config.headers.Authorization === `Bearer ${freshToken}`) {
        return responseWith(config, 200, { ok: true });
      }
      throw requestError(config, 401);
    }) as typeof actual.api.defaults.adapter;

    try {
      const { result } = renderHook(() => useAuth(), { wrapper });
      await waitFor(() => expect(result.current.isInitializing).toBe(false));
      expect(result.current.accessToken).toBeNull();

      // Token expirado em memória: um 401 mid-session dispara o refresh.
      actual.setAccessToken(expiredToken);
      const response = await actual.api.get('/protected');

      expect(response.data).toEqual({ ok: true });
      expect(refreshCalls).toBe(2);
      await waitFor(() => expect(result.current.accessToken).toBe(freshToken));
    } finally {
      actual.api.defaults.adapter = originalAdapter;
      actual.clearAccessToken();
    }
  });

  it('encerra a sessão em 401 mesmo sem unauthorizedHandler registrado', async () => {
    authService.login.mockResolvedValue({ access_token: makeAccessToken() });
    const { result } = await renderAuth();

    await act(async () => {
      await result.current.login('user@example.com', 'secret');
    });
    expect(result.current.isAuthenticated).toBe(true);

    // Simula a janela sem handler (provider desmontado ou ainda não registrado).
    act(() => {
      setUnauthorizedHandler(null);
    });
    // Sem navegação real no jsdom: o fallback de redirect é inócuo aqui.
    window.history.replaceState({}, '', '/login');

    const originalAdapter = api.defaults.adapter;
    // Também responde 401 no refresh: a #381 tenta renovar antes de expirar.
    api.defaults.adapter = (async (config) => {
      throw requestError(config, 401);
    }) as typeof api.defaults.adapter;

    try {
      await act(async () => {
        await expect(api.get('/protected')).rejects.toMatchObject({
          response: { status: 401 },
        });
      });

      await waitFor(() => {
        expect(result.current.accessToken).toBeNull();
        expect(result.current.isAuthenticated).toBe(false);
        expect(getAccessToken()).toBeNull();
      });
    } finally {
      api.defaults.adapter = originalAdapter;
    }
  });

  it('remove a assinatura do store ao desmontar', async () => {
    const { unmount } = await renderAuth();
    const cleanup = apiService.lastSubscriptionCleanup;

    expect(cleanup).not.toBeNull();
    expect(cleanup).not.toHaveBeenCalled();

    unmount();

    expect(cleanup).toHaveBeenCalledTimes(1);
  });
});
