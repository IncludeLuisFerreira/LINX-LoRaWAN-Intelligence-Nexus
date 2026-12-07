import {
  cleanup,
  render,
  screen,
  waitFor,
  within,
} from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { MemoryRouter, Route, Routes } from 'react-router-dom';
import {
  afterEach,
  beforeEach,
  describe,
  expect,
  it,
  vi,
  type Mock,
} from 'vitest';
import Users from './Users';
import { userService, type TenantMemberOutput } from '../../services/user';

vi.mock('../../services/user', async () => {
  const actual = await vi.importActual<typeof import('../../services/user')>(
    '../../services/user',
  );
  return {
    ...actual,
    userService: {
      listMembers: vi.fn(),
      invite: vi.fn(),
      upsertMember: vi.fn(),
      removeMember: vi.fn(),
    },
  };
});

const auth = vi.hoisted(() => ({
  permissions: [] as string[],
  userId: null as string | null,
}));

vi.mock('../../contexts/AuthContext', () => ({
  useAuth: () => ({ permissions: auth.permissions, userId: auth.userId }),
}));

const mocked = userService as unknown as Record<
  'listMembers' | 'invite' | 'upsertMember' | 'removeMember',
  Mock
>;

const members: TenantMemberOutput[] = [
  {
    tenant_id: 'org-1',
    user_id: 'u1',
    email: 'admin@example.com',
    is_admin: true,
    is_active: true,
    is_device_admin: false,
    is_gateway_admin: false,
    created_at: '2026-01-01T00:00:00Z',
    updated_at: '2026-01-01T00:00:00Z',
  },
  {
    tenant_id: 'org-1',
    user_id: 'u2',
    email: 'member@example.com',
    is_admin: false,
    is_active: true,
    is_device_admin: true,
    is_gateway_admin: false,
    created_at: '2026-01-01T00:00:00Z',
    updated_at: '2026-01-01T00:00:00Z',
  },
];

function renderUsers(
  path = '/tenants/org-1/users',
  pattern = '/tenants/:tenantId/users',
) {
  return render(
    <MemoryRouter initialEntries={[path]}>
      <Routes>
        <Route path={pattern} element={<Users />} />
      </Routes>
    </MemoryRouter>,
  );
}

describe('Users', () => {
  beforeEach(() => {
    vi.clearAllMocks();
    auth.permissions = ['tenant:org-1:admin'];
    auth.userId = 'u1';
    mocked.listMembers.mockResolvedValue(members);
    mocked.invite.mockResolvedValue({ invite_token: 'token-123' });
    mocked.upsertMember.mockResolvedValue({ ...members[1], is_admin: true });
    mocked.removeMember.mockResolvedValue(undefined);
  });

  afterEach(() => cleanup());

  it('lista os membros do tenant com papel e status', async () => {
    renderUsers();

    expect(await screen.findByText('admin@example.com')).toBeTruthy();
    expect(screen.getByText('member@example.com')).toBeTruthy();
    expect(screen.getByText('Administrador')).toBeTruthy();
    expect(screen.getAllByText('Ativo')).toHaveLength(2);
    expect(mocked.listMembers).toHaveBeenCalledWith('org-1');
  });

  it('convida um usuário e exibe o link gerado', async () => {
    const user = userEvent.setup();
    renderUsers();
    await screen.findByText('admin@example.com');

    await user.click(screen.getByRole('button', { name: /convidar usuário/i }));
    await user.type(await screen.findByLabelText('E-mail'), 'new@example.com');
    await user.selectOptions(screen.getByLabelText('Papel'), 'admin');
    await user.click(screen.getByRole('button', { name: 'Gerar convite' }));

    await waitFor(() =>
      expect(mocked.invite).toHaveBeenCalledWith('org-1', {
        email: 'new@example.com',
        role: 'admin',
      }),
    );
    expect(await screen.findByRole('status')).toHaveTextContent(
      '/invite/token-123',
    );
  });

  it('não convida sem tenant na rota', async () => {
    const user = userEvent.setup();
    renderUsers('/sem-tenant', '/sem-tenant');
    await screen.findByText('admin@example.com');

    await user.click(screen.getByRole('button', { name: /convidar usuário/i }));
    await user.type(await screen.findByLabelText('E-mail'), 'new@example.com');
    await user.click(screen.getByRole('button', { name: 'Gerar convite' }));

    expect(
      await screen.findByText('Tenant inválido para o convite.'),
    ).toBeTruthy();
    expect(mocked.invite).not.toHaveBeenCalled();
  });

  it('altera o papel de um membro', async () => {
    const user = userEvent.setup();
    renderUsers();
    await screen.findByText('member@example.com');

    await user.click(
      screen.getByRole('button', {
        name: 'Alterar papel de member@example.com',
      }),
    );
    await user.selectOptions(
      await screen.findByLabelText('Novo papel'),
      'admin',
    );
    await user.click(screen.getByRole('button', { name: 'Salvar' }));

    await waitFor(() =>
      expect(mocked.upsertMember).toHaveBeenCalledWith('org-1', {
        user_id: 'u2',
        is_admin: true,
        is_device_admin: true,
        is_gateway_admin: false,
      }),
    );
  });

  it('remove um membro após confirmação', async () => {
    const user = userEvent.setup();
    renderUsers();
    await screen.findByText('member@example.com');

    await user.click(
      screen.getByRole('button', {
        name: 'Remover member@example.com do tenant',
      }),
    );
    const dialog = await screen.findByRole('dialog');
    await user.click(within(dialog).getByRole('button', { name: 'Remover' }));

    await waitFor(() =>
      expect(mocked.removeMember).toHaveBeenCalledWith('org-1', 'u2'),
    );
  });

  it('impede que o usuário remova a própria conta', async () => {
    renderUsers();
    await screen.findByText('admin@example.com');

    expect(
      screen.getByRole('button', {
        name: 'Remover admin@example.com do tenant',
      }),
    ).toBeDisabled();
    expect(mocked.removeMember).not.toHaveBeenCalled();
  });

  it('impede que o usuário rebaixe a própria conta', async () => {
    const user = userEvent.setup();
    mocked.listMembers.mockResolvedValue([
      ...members,
      {
        ...members[1],
        user_id: 'u3',
        email: 'other-admin@example.com',
        is_admin: true,
      },
    ]);
    renderUsers();
    await screen.findByText('admin@example.com');

    await user.click(
      screen.getByRole('button', {
        name: 'Alterar papel de admin@example.com',
      }),
    );
    await user.selectOptions(
      await screen.findByLabelText('Novo papel'),
      'member',
    );
    await user.click(screen.getByRole('button', { name: 'Salvar' }));

    expect(
      await screen.findByText('Você não pode rebaixar a própria conta.'),
    ).toBeTruthy();
    expect(mocked.upsertMember).not.toHaveBeenCalled();
  });

  it('impede rebaixar o último administrador ativo', async () => {
    const user = userEvent.setup();
    auth.userId = 'u2';
    renderUsers();
    await screen.findByText('admin@example.com');

    await user.click(
      screen.getByRole('button', {
        name: 'Alterar papel de admin@example.com',
      }),
    );
    await user.selectOptions(
      await screen.findByLabelText('Novo papel'),
      'member',
    );
    await user.click(screen.getByRole('button', { name: 'Salvar' }));

    expect(
      await screen.findByText(
        'Não é possível rebaixar o último administrador do tenant.',
      ),
    ).toBeTruthy();
    expect(mocked.upsertMember).not.toHaveBeenCalled();
  });

  it('impede remover o último administrador ativo', async () => {
    const user = userEvent.setup();
    auth.userId = 'u2';
    renderUsers();
    await screen.findByText('admin@example.com');

    await user.click(
      screen.getByRole('button', {
        name: 'Remover admin@example.com do tenant',
      }),
    );
    const dialog = await screen.findByRole('dialog');
    await user.click(within(dialog).getByRole('button', { name: 'Remover' }));

    expect(
      await screen.findByText(
        'Não é possível remover o último administrador do tenant.',
      ),
    ).toBeTruthy();
    expect(mocked.removeMember).not.toHaveBeenCalled();
  });

  it('exibe erro da API dentro do diálogo de remoção', async () => {
    const user = userEvent.setup();
    mocked.removeMember.mockRejectedValue(
      Object.assign(new Error('Request failed with status code 500'), {
        isAxiosError: true,
        response: { status: 500, data: { detail: 'Erro interno.' } },
      }),
    );
    renderUsers();
    await screen.findByText('member@example.com');

    await user.click(
      screen.getByRole('button', {
        name: 'Remover member@example.com do tenant',
      }),
    );
    const dialog = await screen.findByRole('dialog');
    await user.click(within(dialog).getByRole('button', { name: 'Remover' }));

    expect(await within(dialog).findByRole('alert')).toHaveTextContent(
      'Erro interno.',
    );
    expect(screen.getByRole('dialog')).toBeTruthy();
  });
});
