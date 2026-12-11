// @vitest-environment jsdom
import { cleanup, render, screen, waitFor } from '@testing-library/react';
import { MemoryRouter, Route, Routes } from 'react-router-dom';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';

const mocks = vi.hoisted(() => ({
  exchangeAuth0Code: vi.fn(),
  clearLoginRedirect: vi.fn(),
  loginWithToken: vi.fn(),
  listTenants: vi.fn(),
}));

vi.mock('../services/auth', () => ({
  exchangeAuth0Code: mocks.exchangeAuth0Code,
  clearLoginRedirect: mocks.clearLoginRedirect,
}));

vi.mock('../services/tenant', () => ({
  tenantService: { list: mocks.listTenants },
}));

vi.mock('../contexts/AuthContext', () => ({
  useAuth: () => ({ loginWithToken: mocks.loginWithToken }),
}));

import AuthCallback from './AuthCallback';

function renderAt(path: string) {
  return render(
    <MemoryRouter initialEntries={[path]}>
      <Routes>
        <Route path="/auth/callback" element={<AuthCallback />} />
        <Route path="/tenants" element={<div>pagina de tenants</div>} />
        <Route path="/onboarding" element={<div>pagina de onboarding</div>} />
        <Route path="/login" element={<div>pagina de login</div>} />
      </Routes>
    </MemoryRouter>,
  );
}

describe('AuthCallback page (Auth0)', () => {
  beforeEach(() => {
    mocks.exchangeAuth0Code.mockReset();
    mocks.clearLoginRedirect.mockReset();
    mocks.loginWithToken.mockReset();
    mocks.listTenants.mockReset();
    mocks.listTenants.mockResolvedValue([{ id: 'tenant-1' }]);
  });

  afterEach(() => {
    cleanup();
  });

  it('troca o code, guarda o token e segue para /tenants', async () => {
    mocks.exchangeAuth0Code.mockResolvedValue({
      access_token: 'platform-token',
    });

    renderAt('/auth/callback?code=code-123&state=state-123');

    expect(await screen.findByText('pagina de tenants')).toBeTruthy();
    expect(mocks.exchangeAuth0Code).toHaveBeenCalledWith(
      'code-123',
      'state-123',
      'http://localhost:3000/auth/callback',
    );
    expect(mocks.loginWithToken).toHaveBeenCalledWith('platform-token');
    expect(mocks.clearLoginRedirect).toHaveBeenCalled();
  });

  it('vai para /onboarding quando o usuário ainda não tem tenant', async () => {
    mocks.exchangeAuth0Code.mockResolvedValue({
      access_token: 'platform-token',
    });
    mocks.listTenants.mockResolvedValue([]);

    renderAt('/auth/callback?code=code-123&state=state-123');

    expect(await screen.findByText('pagina de onboarding')).toBeTruthy();
  });

  it('mostra erro do Auth0 sem tentar trocar o code', async () => {
    renderAt('/auth/callback?error=access_denied&error_description=negado');

    expect(await screen.findByText(/access_denied/)).toBeTruthy();
    expect(mocks.exchangeAuth0Code).not.toHaveBeenCalled();
  });

  it('mostra auth_error devolvido pelo backend', async () => {
    renderAt('/auth/callback?auth_error=invalid_state');

    expect(await screen.findByText(/invalid_state/)).toBeTruthy();
    expect(mocks.exchangeAuth0Code).not.toHaveBeenCalled();
  });

  it('rejeita callback sem code/state', async () => {
    renderAt('/auth/callback?code=code-123');

    expect(
      await screen.findByText(/code\/state ausente/),
    ).toBeTruthy();
    expect(mocks.exchangeAuth0Code).not.toHaveBeenCalled();
  });

  it('mostra erro quando o state diverge do transient', async () => {
    mocks.exchangeAuth0Code.mockRejectedValue(
      new Error('Estado de login inválido ou expirado.'),
    );

    renderAt('/auth/callback?code=code-123&state=wrong');

    expect(
      await screen.findByText(/Estado de login inválido ou expirado/),
    ).toBeTruthy();
    expect(mocks.loginWithToken).not.toHaveBeenCalled();
  });

  it('mostra erro de rede sem prender o usuário em "Concluindo login…"', async () => {
    mocks.exchangeAuth0Code.mockRejectedValue(new Error('network down'));

    renderAt('/auth/callback?code=code-123&state=state-123');

    await waitFor(() =>
      expect(screen.getByText(/network down/)).toBeTruthy(),
    );
  });
});
