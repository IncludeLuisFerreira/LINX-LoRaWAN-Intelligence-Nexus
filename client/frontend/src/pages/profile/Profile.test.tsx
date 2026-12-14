import { afterAll, afterEach, beforeAll, describe, expect, it } from 'vitest';
import { render, screen, waitFor } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { MemoryRouter } from 'react-router-dom';
import { setupServer } from 'msw/node';
import { handlers } from '../../mocks/handlers';
import Profile from './Profile';

const server = setupServer(...handlers);

beforeAll(() => server.listen({ onUnhandledRequest: 'error' }));
afterEach(() => server.resetHandlers());
afterAll(() => server.close());

function renderPage() {
  return render(
    <MemoryRouter>
      <Profile />
    </MemoryRouter>,
  );
}

describe('Profile', () => {
  it('loads and updates personal data', async () => {
    const user = userEvent.setup();
    renderPage();

    const email = await screen.findByLabelText('E-mail');
    await waitFor(() => expect(email).toHaveValue('admin@linx.local'));

    const note = screen.getByLabelText('Apelido / descrição');
    await user.clear(note);
    await user.type(note, 'Operador');
    await user.click(screen.getByRole('button', { name: 'Salvar' }));

    expect(await screen.findByText('Dados atualizados.')).toBeInTheDocument();
  });

  it('shows the plan placeholder tab', async () => {
    const user = userEvent.setup();
    renderPage();

    await screen.findByLabelText('E-mail');
    await user.click(screen.getByRole('tab', { name: 'Plano' }));

    expect(screen.getByText('Plano atual: —')).toBeInTheDocument();
  });
});
