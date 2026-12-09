// @vitest-environment jsdom
import { beforeEach, describe, expect, it, vi } from 'vitest';

const { post } = vi.hoisted(() => ({ post: vi.fn() }));

vi.mock('./api', () => ({ api: { post } }));

import { auth0Configured, buildAuth0LoginUrl, login } from './auth';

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
});
