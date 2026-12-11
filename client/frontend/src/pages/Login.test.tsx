// @vitest-environment jsdom
import { cleanup, render, screen, waitFor } from '@testing-library/react';
import { MemoryRouter } from 'react-router-dom';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { AuthProvider } from '../contexts/AuthContext';
import Login from './Login';

function renderLogin() {
  return render(
    <MemoryRouter>
      <AuthProvider>
        <Login />
      </AuthProvider>
    </MemoryRouter>,
  );
}

const replace = vi.fn();

function stubLocation(search = '') {
  Object.defineProperty(window, 'location', {
    configurable: true,
    value: {
      origin: 'http://localhost:4321',
      pathname: '/login',
      search,
      hash: '',
      replace,
      assign: vi.fn(),
    },
  });
}

describe('Login page (Auth0)', () => {
  beforeEach(() => {
    replace.mockReset();
    sessionStorage.clear();
    stubLocation();
    vi.stubEnv('VITE_AUTH0_DOMAIN', 'tenant.example.auth0.com');
    vi.stubEnv('VITE_AUTH0_CLIENT_ID', 'client-id');
    vi.stubEnv('VITE_AUTH0_AUDIENCE', 'https://api.linx.test');
    vi.stubEnv('VITE_AUTH0_SCOPE', 'openid profile email');
  });

  afterEach(() => {
    cleanup();
    sessionStorage.clear();
    vi.unstubAllEnvs();
  });

  it('redireciona para a Hosted UI do Auth0 com redirect_uri do callback', async () => {
    renderLogin();

    await waitFor(() => expect(replace).toHaveBeenCalledTimes(1));
    const url = new URL(replace.mock.calls[0][0] as string);

    expect(url.origin).toBe('https://tenant.example.auth0.com');
    expect(url.pathname).toBe('/authorize');
    expect(url.searchParams.get('client_id')).toBe('client-id');
    expect(url.searchParams.get('redirect_uri')).toBe(
      'http://localhost:4321/auth/callback',
    );
    expect(url.searchParams.get('response_type')).toBe('code');
    expect(url.searchParams.get('code_challenge_method')).toBe('S256');
    expect(url.searchParams.get('audience')).toBe('https://api.linx.test');
  });

  it('não redireciona de novo dentro do throttle e oferece link manual', async () => {
    sessionStorage.setItem('linx.login-redirect-at', String(Date.now()));

    renderLogin();

    expect(
      await screen.findByText('Não foi possível concluir o login automático.'),
    ).toBeTruthy();
    expect(replace).not.toHaveBeenCalled();

    const link = screen.getByRole('link', { name: 'Entrar com Auth0' });
    expect(link.getAttribute('href')).toContain(
      'https://tenant.example.auth0.com/authorize',
    );
  });

  it('oferece criação de conta pelo Auth0 com screen_hint=signup', async () => {
    sessionStorage.setItem('linx.login-redirect-at', String(Date.now()));

    renderLogin();

    const link = await screen.findByRole('link', { name: 'Criar conta' });
    link.click();

    await waitFor(() =>
      expect(window.location.assign).toHaveBeenCalledTimes(1),
    );
    const url = new URL(
      (window.location.assign as ReturnType<typeof vi.fn>).mock
        .calls[0][0] as string,
    );

    expect(url.searchParams.get('screen_hint')).toBe('signup');
  });

  it('mostra erro quando Auth0 não está configurado', async () => {
    vi.stubEnv('VITE_AUTH0_DOMAIN', '');
    vi.stubEnv('VITE_AUTH0_CLIENT_ID', '');

    renderLogin();

    expect(await screen.findByText(/Auth0 não configurado/)).toBeTruthy();
    expect(replace).not.toHaveBeenCalled();
  });
});
