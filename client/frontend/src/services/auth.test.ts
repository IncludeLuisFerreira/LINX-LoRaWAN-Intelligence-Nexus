import { beforeEach, describe, expect, it, vi } from 'vitest';

const { post } = vi.hoisted(() => ({ post: vi.fn() }));

vi.mock('./api', () => ({ api: { post } }));

import { login, buildCognitoLoginUrl, exchangeCognitoCode } from './auth';

describe('login', () => {
  beforeEach(() => {
    post.mockReset();
  });

  it('posts the credentials to /auth/login and returns the access token', async () => {
    post.mockResolvedValue({ data: { access_token: 'jwt-access' } });

    await expect(login('user@example.com', 'secret')).resolves.toEqual({
      access_token: 'jwt-access',
    });
    expect(post).toHaveBeenCalledWith('/auth/login', {
      email: 'user@example.com',
      password: 'secret',
    });
  });

  it('propagates backend errors', async () => {
    post.mockRejectedValue(new Error('Invalid credentials'));

    await expect(login('user@example.com', 'wrong')).rejects.toThrow(
      'Invalid credentials',
    );
  });

  it('builds the Cognito login URL with platform mode and redirect', () => {
    vi.stubEnv('VITE_AUTH_URL', '/api/auth');
    const url = new URL(
      buildCognitoLoginUrl('http://localhost:5173/auth/callback'),
    );

    expect(url.pathname).toBe('/api/auth/login');
    expect(url.searchParams.get('mode')).toBe('platform');
    expect(url.searchParams.get('redirect_to')).toBe(
      'http://localhost:5173/auth/callback',
    );
    expect(url.searchParams.get('signup')).toBeNull();
    vi.unstubAllEnvs();
  });

  it('adds signup=1 when building the Cognito signup URL', () => {
    vi.stubEnv('VITE_AUTH_URL', '/api/auth');
    const url = new URL(
      buildCognitoLoginUrl('http://localhost:5173/auth/callback', true),
    );

    expect(url.searchParams.get('signup')).toBe('1');
    vi.unstubAllEnvs();
  });

  it('exchanges the Cognito code for an identity_api JWT', async () => {
    post.mockResolvedValue({ data: { access_token: 'jwt-access' } });

    await expect(exchangeCognitoCode('one-time-code')).resolves.toEqual({
      access_token: 'jwt-access',
    });
    expect(post).toHaveBeenCalledWith('/auth/cognito/exchange', {
      code: 'one-time-code',
    });
  });
});
