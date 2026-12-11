// @vitest-environment jsdom
import { StrictMode, type ReactNode } from 'react';
import { act, cleanup, renderHook, waitFor } from '@testing-library/react';
import { MemoryRouter } from 'react-router-dom';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { AuthProvider, useAuth } from './AuthContext';
import { clearAccessToken, getAccessToken } from '../services/api';

const authService = vi.hoisted(() => ({ login: vi.fn() }));
const apiService = vi.hoisted(() => ({ refreshAccessToken: vi.fn() }));

vi.mock('../services/auth', () => ({ login: authService.login }));
vi.mock('../services/api', async (importOriginal) => {
  const actual = await importOriginal<typeof import('../services/api')>();
  return { ...actual, refreshAccessToken: apiService.refreshAccessToken };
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

function makeAccessToken(): string {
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
      exp: Math.floor(Date.now() / 1000) + 3600,
    }),
    'signature',
  ].join('.');
}

describe('AuthContext', () => {
  beforeEach(() => {
    authService.login.mockReset();
    apiService.refreshAccessToken.mockReset();
    apiService.refreshAccessToken.mockRejectedValue(
      new Error('no refresh cookie'),
    );
    clearAccessToken();
  });

  afterEach(() => {
    cleanup();
    clearAccessToken();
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

    expect(result.current.accessToken).toBeNull();
    expect(result.current.isAuthenticated).toBe(false);
    expect(result.current.userId).toBeNull();
    expect(getAccessToken()).toBeNull();
  });

  it('restaura a sessão via refresh na montagem', async () => {
    const token = makeAccessToken();
    apiService.refreshAccessToken.mockResolvedValue(token);

    const { result } = renderHook(() => useAuth(), { wrapper });

    expect(result.current.isInitializing).toBe(true);
    expect(result.current.accessToken).toBeNull();

    await waitFor(() =>
      expect(result.current.isInitializing).toBe(false),
    );

    expect(apiService.refreshAccessToken).toHaveBeenCalledTimes(1);
    expect(result.current.accessToken).toBe(token);
    expect(result.current.isAuthenticated).toBe(true);
    expect(result.current.userId).toBe('user-1');
    expect(result.current.email).toBe('user@example.com');
  });

  it('permanece deslogado quando o refresh inicial falha', async () => {
    const { result } = renderHook(() => useAuth(), { wrapper });

    await waitFor(() =>
      expect(result.current.isInitializing).toBe(false),
    );

    expect(result.current.accessToken).toBeNull();
    expect(result.current.isAuthenticated).toBe(false);
    expect(result.current.userId).toBeNull();
    expect(result.current.email).toBeNull();
  });

  it('não duplica o POST de refresh no double-mount do StrictMode', async () => {
    const actual = await vi.importActual<typeof import('../services/api')>(
      '../services/api',
    );
    apiService.refreshAccessToken.mockImplementation(
      actual.refreshAccessToken,
    );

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

      await waitFor(() =>
        expect(result.current.isInitializing).toBe(false),
      );

      expect(refreshCalls).toBe(1);
      expect(result.current.accessToken).toBe(token);
    } finally {
      actual.api.defaults.adapter = originalAdapter;
      actual.clearAccessToken();
    }
  });
});
