// @vitest-environment jsdom
import { cleanup, render, screen } from '@testing-library/react';
import { MemoryRouter, Route, Routes } from 'react-router-dom';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import CognitoCallback from './CognitoCallback';

const mocks = vi.hoisted(() => ({
  exchangeCognitoCode: vi.fn(),
  loginWithToken: vi.fn(),
  listTenants: vi.fn(),
}));

vi.mock('../services/auth', () => ({
  exchangeCognitoCode: mocks.exchangeCognitoCode,
}));

vi.mock('../services/tenant', () => ({
  tenantService: { list: mocks.listTenants },
}));

vi.mock('../contexts/AuthContext', () => ({
  useAuth: () => ({ loginWithToken: mocks.loginWithToken }),
}));

function renderCallback() {
  return render(
    <MemoryRouter initialEntries={['/auth/callback?code=one-time-code']}>
      <Routes>
        <Route path="/auth/callback" element={<CognitoCallback />} />
        <Route path="/tenants" element={<div>Lista de tenants</div>} />
        <Route path="/onboarding" element={<div>Onboarding</div>} />
      </Routes>
    </MemoryRouter>,
  );
}

describe('CognitoCallback', () => {
  beforeEach(() => {
    mocks.exchangeCognitoCode.mockReset();
    mocks.loginWithToken.mockReset();
    mocks.listTenants.mockReset();
  });

  afterEach(() => {
    cleanup();
    vi.restoreAllMocks();
  });

  it('redireciona para a lista de tenants após trocar o code', async () => {
    mocks.exchangeCognitoCode.mockResolvedValue({ access_token: 'jwt' });
    mocks.listTenants.mockResolvedValue([{ id: 'tenant-1' }]);

    renderCallback();

    expect(await screen.findByText('Lista de tenants')).toBeTruthy();
    expect(mocks.loginWithToken).toHaveBeenCalledWith('jwt');
  });

  it('cai para a lista quando há mais de um tenant', async () => {
    mocks.exchangeCognitoCode.mockResolvedValue({ access_token: 'jwt' });
    mocks.listTenants.mockResolvedValue([
      { id: 'tenant-1' },
      { id: 'tenant-2' },
    ]);

    renderCallback();

    expect(await screen.findByText('Lista de tenants')).toBeTruthy();
  });

  it('abre o onboarding no primeiro acesso, sem tenant', async () => {
    mocks.exchangeCognitoCode.mockResolvedValue({ access_token: 'jwt' });
    mocks.listTenants.mockResolvedValue([]);

    renderCallback();

    expect(await screen.findByText('Onboarding')).toBeTruthy();
  });

  it('cai para a lista se a consulta de tenants falhar', async () => {
    const consoleError = vi
      .spyOn(console, 'error')
      .mockImplementation(() => {});
    mocks.exchangeCognitoCode.mockResolvedValue({ access_token: 'jwt' });
    mocks.listTenants.mockRejectedValue(new Error('network'));

    renderCallback();

    expect(await screen.findByText('Lista de tenants')).toBeTruthy();
    expect(consoleError).toHaveBeenCalled();
  });

  it('mostra erro quando a troca do code falha', async () => {
    mocks.exchangeCognitoCode.mockRejectedValue(
      new Error('Código de login inválido'),
    );

    renderCallback();

    expect(await screen.findByText('Falha no login')).toBeTruthy();
    expect(screen.getByText('Código de login inválido')).toBeTruthy();
    expect(mocks.loginWithToken).not.toHaveBeenCalled();
  });
});
