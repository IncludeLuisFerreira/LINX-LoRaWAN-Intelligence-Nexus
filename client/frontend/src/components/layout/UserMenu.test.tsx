import { describe, expect, it, vi } from 'vitest';
import { render, screen } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { MemoryRouter } from 'react-router-dom';

const { signOutMock } = vi.hoisted(() => ({ signOutMock: vi.fn() }));

vi.mock('../../contexts/AuthContext', () => ({
  useAuth: () => ({ email: 'user@example.com', signOut: signOutMock }),
}));

import { UserMenu } from './UserMenu';

function renderMenu() {
  return render(
    <MemoryRouter>
      <UserMenu />
    </MemoryRouter>,
  );
}

describe('UserMenu', () => {
  it('shows the account and opens Geral/Plano/Sair options', async () => {
    const user = userEvent.setup();
    renderMenu();

    expect(screen.getByText('user@example.com')).toBeInTheDocument();

    await user.click(screen.getByRole('button', { name: 'Menu do usuário' }));

    expect(screen.getByRole('button', { name: 'Geral' })).toBeInTheDocument();
    expect(screen.getByRole('button', { name: 'Plano' })).toBeInTheDocument();
    expect(screen.getByRole('button', { name: 'Sair' })).toBeInTheDocument();
  });

  it('signs out from the menu', async () => {
    const user = userEvent.setup();
    signOutMock.mockClear();
    renderMenu();

    await user.click(screen.getByRole('button', { name: 'Menu do usuário' }));
    await user.click(screen.getByRole('button', { name: 'Sair' }));

    expect(signOutMock).toHaveBeenCalledTimes(1);
  });
});
