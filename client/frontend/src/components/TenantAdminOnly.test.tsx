// @vitest-environment jsdom
import { cleanup, render, screen } from '@testing-library/react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { MemoryRouter, Route, Routes } from 'react-router-dom';
import { TenantAdminOnly } from './TenantAdminOnly';

const auth = vi.hoisted(() => ({
  permissions: [] as string[],
}));

vi.mock('../contexts/AuthContext', () => ({
  useAuth: () => ({ permissions: auth.permissions }),
}));

function renderGuard() {
  return render(
    <MemoryRouter initialEntries={['/tenants/t1/users']}>
      <Routes>
        <Route
          path="/tenants/:tenantId/users"
          element={
            <TenantAdminOnly>
              <div>CONTEUDO</div>
            </TenantAdminOnly>
          }
        />
        <Route path="/tenants/:tenantId" element={<div>REDIRECIONADO</div>} />
      </Routes>
    </MemoryRouter>,
  );
}

describe('TenantAdminOnly', () => {
  beforeEach(() => {
    auth.permissions = [];
  });

  afterEach(() => cleanup());

  it('redireciona quem não é admin do tenant', () => {
    renderGuard();

    expect(screen.getByText('REDIRECIONADO')).toBeTruthy();
    expect(screen.queryByText('CONTEUDO')).toBeNull();
  });

  it('renderiza para admin do tenant', () => {
    auth.permissions = ['tenant:t1:admin'];
    renderGuard();

    expect(screen.getByText('CONTEUDO')).toBeTruthy();
  });

  it('renderiza para admin global', () => {
    auth.permissions = ['user:read'];
    renderGuard();

    expect(screen.getByText('CONTEUDO')).toBeTruthy();
  });
});
