// @vitest-environment jsdom
import { cleanup, render, screen } from '@testing-library/react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import Login from './Login';

const replace = vi.fn();

function stubLocation() {
  Object.defineProperty(window, 'location', {
    configurable: true,
    value: {
      origin: 'http://localhost:4321',
      pathname: '/login',
      search: '',
      hash: '',
      replace,
    },
  });
}

describe('Login page', () => {
  beforeEach(() => {
    replace.mockReset();
    sessionStorage.clear();
    stubLocation();
  });

  afterEach(() => {
    cleanup();
    sessionStorage.clear();
  });

  it('redireciona para a Hosted UI do Cognito com redirect_to do callback', () => {
    render(<Login />);

    expect(replace).toHaveBeenCalledTimes(1);
    const url = new URL(replace.mock.calls[0][0] as string);

    expect(url.pathname).toBe('/api/auth/login');
    expect(url.searchParams.get('mode')).toBe('platform');
    expect(url.searchParams.get('redirect_to')).toBe(
      'http://localhost:4321/auth/callback',
    );
  });

  it('marca o redirecionamento para evitar loop em falha do callback', () => {
    render(<Login />);

    expect(sessionStorage.getItem('linx.login-redirect-at')).not.toBeNull();
  });

  it('não redireciona de novo dentro do throttle e oferece link manual', () => {
    sessionStorage.setItem('linx.login-redirect-at', String(Date.now()));

    render(<Login />);

    expect(replace).not.toHaveBeenCalled();
    expect(
      screen.getByText('Não foi possível concluir o login automático.'),
    ).toBeTruthy();

    const link = screen.getByRole('link', { name: 'Entrar com Cognito' });
    expect(link.getAttribute('href')).toMatch(/\/api\/auth\/login\?/);
  });

  it('oferece criação de conta pelo Cognito com signup=1', () => {
    sessionStorage.setItem('linx.login-redirect-at', String(Date.now()));

    render(<Login />);

    const link = screen.getByRole('link', { name: 'Criar conta' });
    const url = new URL(link.getAttribute('href') ?? '');

    expect(url.pathname).toBe('/api/auth/login');
    expect(url.searchParams.get('mode')).toBe('platform');
    expect(url.searchParams.get('signup')).toBe('1');
    expect(url.searchParams.get('redirect_to')).toMatch(/\/auth\/callback$/);
  });
});
