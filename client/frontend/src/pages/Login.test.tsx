// @vitest-environment jsdom
import {
  cleanup,
  fireEvent,
  render,
  screen,
  waitFor,
} from '@testing-library/react';
import { MemoryRouter, Route, Routes } from 'react-router-dom';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { AuthProvider } from '../contexts/AuthContext';
import Login from './Login';

const { loginMock } = vi.hoisted(() => ({ loginMock: vi.fn() }));

vi.mock('../services/auth', async (importOriginal) => {
  const actual = await importOriginal<typeof import('../services/auth')>();
  return { ...actual, login: loginMock };
});

function renderLogin() {
  return render(
    <MemoryRouter>
      <AuthProvider>
        <Login />
      </AuthProvider>
    </MemoryRouter>,
  );
}

function renderDevLogin() {
  return render(
    <MemoryRouter initialEntries={['/login']}>
      <AuthProvider>
        <Routes>
          <Route path="/login" element={<Login />} />
          <Route path="/tenants" element={<div>pagina de tenants</div>} />
        </Routes>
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

describe('Login page (dev local)', () => {
  beforeEach(() => {
    loginMock.mockReset();
    replace.mockReset();
    sessionStorage.clear();
    stubLocation();
    vi.stubEnv('VITE_DEV_LOGIN', 'true');
  });

  afterEach(() => {
    cleanup();
    sessionStorage.clear();
    vi.unstubAllEnvs();
  });

  it('exibe o formulário local quando VITE_DEV_LOGIN=true', () => {
    renderDevLogin();

    expect(screen.getByLabelText('E-mail')).toBeTruthy();
    expect(screen.getByLabelText('Senha')).toBeTruthy();
    expect(screen.getByRole('button', { name: 'Entrar' })).toBeTruthy();
    expect(replace).not.toHaveBeenCalled();
  });

  it('envia as credenciais e navega para a aplicação autenticada', async () => {
    loginMock.mockResolvedValue({ access_token: 'dev-access-token' });
    renderDevLogin();

    fireEvent.change(screen.getByLabelText('E-mail'), {
      target: { value: 'admin@linx.local' },
    });
    fireEvent.change(screen.getByLabelText('Senha'), {
      target: { value: 'admin12345' },
    });
    fireEvent.click(screen.getByRole('button', { name: 'Entrar' }));

    expect(await screen.findByText('pagina de tenants')).toBeTruthy();
    expect(loginMock).toHaveBeenCalledWith('admin@linx.local', 'admin12345');
  });

  it('mostra mensagem clara para credenciais inválidas', async () => {
    loginMock.mockRejectedValue({
      isAxiosError: true,
      response: { status: 401 },
    });
    renderDevLogin();

    fireEvent.change(screen.getByLabelText('E-mail'), {
      target: { value: 'admin@linx.local' },
    });
    fireEvent.change(screen.getByLabelText('Senha'), {
      target: { value: 'senha-errada' },
    });
    fireEvent.click(screen.getByRole('button', { name: 'Entrar' }));

    const alert = await screen.findByRole('alert');
    expect(alert.textContent).toContain('E-mail ou senha inválidos.');
  });

  it('mostra mensagem de falha de rede', async () => {
    loginMock.mockRejectedValue({ isAxiosError: true });
    renderDevLogin();

    fireEvent.change(screen.getByLabelText('E-mail'), {
      target: { value: 'admin@linx.local' },
    });
    fireEvent.change(screen.getByLabelText('Senha'), {
      target: { value: 'admin12345' },
    });
    fireEvent.click(screen.getByRole('button', { name: 'Entrar' }));

    const alert = await screen.findByRole('alert');
    expect(alert.textContent).toContain('Falha de rede');
  });

  it('não expõe o formulário local quando a flag está desligada', () => {
    vi.stubEnv('VITE_DEV_LOGIN', 'false');
    vi.stubEnv('VITE_AUTH0_DOMAIN', 'tenant.example.auth0.com');
    vi.stubEnv('VITE_AUTH0_CLIENT_ID', 'client-id');
    vi.stubEnv('VITE_AUTH0_AUDIENCE', 'https://api.linx.test');
    sessionStorage.setItem('linx.login-redirect-at', String(Date.now()));

    renderDevLogin();

    expect(screen.queryByLabelText('E-mail')).toBeNull();
    expect(screen.getByText('Entrar com Auth0')).toBeTruthy();
  });
});
