// @vitest-environment jsdom
import { beforeEach, describe, expect, it, vi } from 'vitest';

const { post } = vi.hoisted(() => ({ post: vi.fn() }));

vi.mock('./api', () => ({ api: { post } }));

import {
  auth0Configured,
  buildAuth0LoginUrl,
  buildAuth0LogoutUrl,
  devLoginEnabled,
  exchangeAuth0Code,
  login,
  LOGOUT_TIMEOUT_MS,
  logout,
  missingAuth0Config,
} from './auth';

function makeAccessToken(exp = Math.floor(Date.now() / 1000) + 3600): string {
  const encode = (value: object) =>
    btoa(JSON.stringify(value))
      .replace(/\+/g, '-')
      .replace(/\//g, '_')
      .replace(/=+$/, '');

  return [
    encode({ alg: 'none', typ: 'JWT' }),
    encode({ sub: 'auth0|user', type: 'access', exp }),
    'signature',
  ].join('.');
}

async function storedState(): Promise<string> {
  await buildAuth0LoginUrl('http://localhost:5173/auth/callback');
  const state = sessionStorage.getItem('linx.auth0.state');
  if (!state) throw new Error('state não persistido');
  return state;
}

describe('auth service', () => {
  beforeEach(() => {
    post.mockReset();
    sessionStorage.clear();
    vi.stubEnv('VITE_AUTH0_DOMAIN', 'tenant.example.auth0.com');
    vi.stubEnv('VITE_AUTH0_CLIENT_ID', 'client-id');
    vi.stubEnv('VITE_AUTH0_AUDIENCE', 'https://api.linx.test');
    vi.stubEnv('VITE_AUTH0_SCOPE', 'openid profile email');
  });

  it('posts credentials to /auth/login and returns access token', async () => {
    post.mockResolvedValue({ data: { access_token: 'jwt-access' } });

    await expect(login('user@example.com', 'secret')).resolves.toEqual({
      access_token: 'jwt-access',
    });
    expect(post).toHaveBeenCalledWith('/auth/login', {
      email: 'user@example.com',
      password: 'secret',
    });
  });

  it('reports when Auth0 is configured', () => {
    expect(auth0Configured()).toBe(true);
    vi.stubEnv('VITE_AUTH0_DOMAIN', '');
    expect(auth0Configured()).toBe(false);
  });

  it('enables local dev login only when VITE_DEV_LOGIN is "true"', () => {
    expect(devLoginEnabled()).toBe(false);
    vi.stubEnv('VITE_DEV_LOGIN', 'true');
    expect(devLoginEnabled()).toBe(true);
    vi.stubEnv('VITE_DEV_LOGIN', 'false');
    expect(devLoginEnabled()).toBe(false);
  });

  it('requires audience and reports every missing variable', () => {
    vi.stubEnv('VITE_AUTH0_AUDIENCE', '');
    expect(missingAuth0Config()).toEqual(['VITE_AUTH0_AUDIENCE']);
    vi.stubEnv('VITE_AUTH0_DOMAIN', '');
    expect(missingAuth0Config()).toEqual([
      'VITE_AUTH0_DOMAIN',
      'VITE_AUTH0_AUDIENCE',
    ]);
  });

  it('builds Auth0 authorize URL with PKCE and stores transient state', async () => {
    const url = new URL(
      await buildAuth0LoginUrl('http://localhost:5173/auth/callback'),
    );

    expect(url.origin).toBe('https://tenant.example.auth0.com');
    expect(url.pathname).toBe('/authorize');
    expect(url.searchParams.get('client_id')).toBe('client-id');
    expect(url.searchParams.get('redirect_uri')).toBe(
      'http://localhost:5173/auth/callback',
    );
    expect(url.searchParams.get('response_type')).toBe('code');
    expect(url.searchParams.get('scope')).toBe('openid profile email');
    expect(url.searchParams.get('audience')).toBe('https://api.linx.test');
    expect(url.searchParams.get('code_challenge_method')).toBe('S256');
    expect(url.searchParams.get('state')).toBeTruthy();
    expect(url.searchParams.get('nonce')).toBeTruthy();
    expect(url.searchParams.get('code_challenge')).toBeTruthy();

    expect(sessionStorage.getItem('linx.auth0.state')).toBe(
      url.searchParams.get('state'),
    );
    expect(sessionStorage.getItem('linx.auth0.nonce')).toBeTruthy();
    expect(sessionStorage.getItem('linx.auth0.verifier')).toBeTruthy();
  });

  it('adds screen_hint=signup when requested', async () => {
    const url = new URL(
      await buildAuth0LoginUrl('http://localhost:5173/auth/callback', true),
    );
    expect(url.searchParams.get('screen_hint')).toBe('signup');
  });

  it('reutiliza a mesma promise em chamadas concorrentes (StrictMode)', async () => {
    const first = buildAuth0LoginUrl('http://localhost:5173/auth/callback');
    const second = buildAuth0LoginUrl('http://localhost:5173/auth/callback');

    await expect(first).resolves.toBe(await second);
  });

  it('fails to build the URL when audience is missing', async () => {
    vi.stubEnv('VITE_AUTH0_AUDIENCE', '');
    await expect(
      buildAuth0LoginUrl('http://localhost:5173/auth/callback'),
    ).rejects.toThrow(/VITE_AUTH0_AUDIENCE/);
  });

  it('exchanges the code with state/nonce/code_verifier and returns a JWT', async () => {
    const state = await storedState();
    const verifier = sessionStorage.getItem('linx.auth0.verifier');
    const nonce = sessionStorage.getItem('linx.auth0.nonce');
    const token = makeAccessToken();
    post.mockResolvedValue({ data: { access_token: token } });

    await expect(
      exchangeAuth0Code(
        'code-123',
        state,
        'http://localhost:5173/auth/callback',
      ),
    ).resolves.toEqual({ access_token: token });

    expect(post).toHaveBeenCalledWith(
      '/auth/auth0/exchange',
      {
        code: 'code-123',
        code_verifier: verifier,
        nonce,
        redirect_uri: 'http://localhost:5173/auth/callback',
      },
      { timeout: 15_000 },
    );
    expect(sessionStorage.getItem('linx.auth0.state')).toBeNull();
  });

  it('rejects a state that does not match the stored transient', async () => {
    await storedState();

    await expect(
      exchangeAuth0Code(
        'code-123',
        'wrong-state',
        'http://localhost:5173/auth/callback',
      ),
    ).rejects.toThrow('Estado de login inválido ou expirado.');
    expect(post).not.toHaveBeenCalled();
    expect(sessionStorage.getItem('linx.auth0.state')).toBeNull();
  });

  it('rejects an opaque (non-JWT) access token', async () => {
    const state = await storedState();
    post.mockResolvedValue({ data: { access_token: 'opaque-token' } });

    await expect(
      exchangeAuth0Code(
        'code-123',
        state,
        'http://localhost:5173/auth/callback',
      ),
    ).rejects.toThrow('Resposta de autenticação inválida.');
  });

  it('rejects a missing access token', async () => {
    const state = await storedState();
    post.mockResolvedValue({ data: {} });

    await expect(
      exchangeAuth0Code(
        'code-123',
        state,
        'http://localhost:5173/auth/callback',
      ),
    ).rejects.toThrow('Resposta de autenticação inválida.');
  });

  it('propagates token endpoint failures', async () => {
    const state = await storedState();
    post.mockRejectedValue(new Error('network down'));

    await expect(
      exchangeAuth0Code(
        'code-123',
        state,
        'http://localhost:5173/auth/callback',
      ),
    ).rejects.toThrow('network down');
    expect(sessionStorage.getItem('linx.auth0.state')).toBeNull();
  });

  it('posts logout with the anti-CSRF header and a bounded timeout', async () => {
    post.mockResolvedValue({ data: undefined });

    await logout();

    expect(post).toHaveBeenCalledWith('/auth/logout', undefined, {
      timeout: LOGOUT_TIMEOUT_MS,
      headers: { 'X-Requested-With': 'XMLHttpRequest' },
    });
    expect(LOGOUT_TIMEOUT_MS).toBe(5000);
  });

  it('builds the Auth0 logout URL with client_id and returnTo', () => {
    const url = new URL(
      buildAuth0LogoutUrl('http://localhost:5173/login') as string,
    );

    expect(url.origin).toBe('https://tenant.example.auth0.com');
    expect(url.pathname).toBe('/v2/logout');
    expect(url.searchParams.get('client_id')).toBe('client-id');
    expect(url.searchParams.get('returnTo')).toBe(
      'http://localhost:5173/login',
    );
  });
});
