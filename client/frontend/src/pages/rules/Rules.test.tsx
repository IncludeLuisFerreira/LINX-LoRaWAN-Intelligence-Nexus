import {
  afterAll,
  afterEach,
  beforeAll,
  describe,
  expect,
  it,
  vi,
} from 'vitest';
import { render, screen, within, waitFor } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { MemoryRouter } from 'react-router-dom';
import { http, HttpResponse } from 'msw';
import { setupServer } from 'msw/node';
import { handlers } from '../../mocks/handlers';
import { applicationService } from '../../services/app';
import { deviceService } from '../../services/device';
import { tenantService } from '../../services/tenant';
import Rules from './Rules';

const server = setupServer(...handlers);

beforeAll(async () => {
  server.listen({ onUnhandledRequest: 'error' });
  const tenants = await tenantService.list();
  const apps = await applicationService.listByTenant(tenants[0].id);
  await deviceService.create({
    dev_eui: 'aabbccddeeff0010',
    app_id: apps[0].id,
    join_eui: '1122334455667788',
    app_key: '00112233445566778899aabbccddeeff',
    device_profile_id: 'profile-test',
    sensor_type: 'temperature',
  });
});
afterEach(() => server.resetHandlers());
afterAll(() => server.close());

function renderPage() {
  return render(
    <MemoryRouter>
      <Rules />
    </MemoryRouter>,
  );
}

async function fillRule(user: ReturnType<typeof userEvent.setup>) {
  const appOption = await screen.findByRole('option', {
    name: 'Organização Alfa / App Sensores',
  });
  await user.selectOptions(screen.getByLabelText('Aplicação'), appOption);
  const fieldOption = await screen.findByRole('option', {
    name: 'Temperatura (°C)',
  });
  await user.selectOptions(
    screen.getByLabelText('Campo do sensor'),
    fieldOption,
  );
  await user.selectOptions(screen.getByLabelText('Operador'), '>');
  const threshold = screen.getByLabelText('Limite');
  await user.clear(threshold);
  await user.type(threshold, '40');
  await user.selectOptions(screen.getByLabelText('Ação'), 'downlink');
}

describe('Rules', () => {
  it('creates a rule with the required fields and lists it', async () => {
    const user = userEvent.setup();
    const stored: unknown[] = [];
    let created: unknown;
    server.use(
      http.get('*/api/v1/rules', () => HttpResponse.json(stored)),
      http.post('*/api/v1/rules', async ({ request }) => {
        created = await request.json();
        const rule = { id: 'rule-1', ...(created as object) };
        stored.push(rule);
        return HttpResponse.json(rule, { status: 201 });
      }),
    );

    renderPage();

    expect(
      await screen.findByText('Nenhuma regra cadastrada'),
    ).toBeInTheDocument();
    await fillRule(user);
    const appSelect = screen.getByLabelText('Aplicação') as HTMLSelectElement;
    const selectedAppId = appSelect.value;
    await user.click(screen.getByRole('button', { name: 'Criar regra' }));

    expect(await screen.findByText('temperature')).toBeInTheDocument();
    expect(screen.getByText('40')).toBeInTheDocument();
    expect(screen.getByText('downlink')).toBeInTheDocument();
    expect(created).toEqual({
      application_id: selectedAppId,
      sensor_field: 'temperature',
      operator: '>',
      threshold: 40,
      action_type: 'downlink',
      notification_contact_ids: [],
    });
  });

  it('offers the required operator and action options', () => {
    renderPage();

    expect(screen.getByLabelText('Operador')).toHaveTextContent('==');
    expect(screen.getByLabelText('Operador')).toHaveTextContent('!=');
    expect(screen.getByLabelText('Ação')).toHaveTextContent('Telegram');
    expect(screen.getByLabelText('Ação')).toHaveTextContent('E-mail');
  });

  it('does not submit when sensor_field is empty', async () => {
    const user = userEvent.setup();
    const post = vi.fn();
    server.use(
      http.get('*/api/v1/rules', () => HttpResponse.json([])),
      http.post('*/api/v1/rules', async ({ request }) => {
        post(await request.json());
        return HttpResponse.json({}, { status: 201 });
      }),
    );

    renderPage();
    await user.click(screen.getByRole('button', { name: 'Criar regra' }));

    expect(
      await screen.findByText('Informe o campo do sensor'),
    ).toBeInTheDocument();
    expect(post).not.toHaveBeenCalled();
  });

  it('shows an error returned by the API', async () => {
    const user = userEvent.setup();
    server.use(
      http.get('*/api/v1/rules', () => HttpResponse.json([])),
      http.post('*/api/v1/rules', () =>
        HttpResponse.json({ detail: 'backend indisponível' }, { status: 500 }),
      ),
    );

    renderPage();
    await fillRule(user);
    await user.click(screen.getByRole('button', { name: 'Criar regra' }));

    expect(await screen.findByRole('alert')).toHaveTextContent(
      'backend indisponível',
    );
  });

  it('retries the listing after a GET failure', async () => {
    const user = userEvent.setup();
    let calls = 0;
    server.use(
      http.get('*/api/v1/rules', () => {
        calls += 1;
        return calls === 1
          ? HttpResponse.json({ detail: 'falha ao listar' }, { status: 500 })
          : HttpResponse.json([]);
      }),
    );

    renderPage();

    expect(await screen.findByRole('alert')).toHaveTextContent(
      'falha ao listar',
    );
    await user.click(screen.getByRole('button', { name: 'Tentar novamente' }));

    expect(
      await screen.findByText('Nenhuma regra cadastrada'),
    ).toBeInTheDocument();
  });

  it('edits a rule through the modal and reloads the list', async () => {
    const user = userEvent.setup();
    const stored = [
      {
        id: 'rule-1',
        application_id: 'app-1',
        sensor_field: 'temperatura',
        operator: '>',
        threshold: 40,
        action_type: 'downlink',
      },
    ];
    let patched: unknown;
    server.use(
      http.get('*/api/v1/rules', () => HttpResponse.json(stored)),
      http.patch('*/api/v1/rules/:rule_id', async ({ request }) => {
        patched = await request.json();
        Object.assign(stored[0], patched as object);
        return HttpResponse.json(stored[0]);
      }),
    );

    renderPage();

    expect(await screen.findByText('temperatura')).toBeInTheDocument();
    await user.click(screen.getByRole('button', { name: 'Editar' }));

    const dialog = await screen.findByRole('dialog');
    const limit = within(dialog).getByLabelText('Limite');
    await user.clear(limit);
    await user.type(limit, '55');
    await user.click(within(dialog).getByRole('button', { name: 'Salvar' }));

    expect(await screen.findByText('55')).toBeInTheDocument();
    expect(patched).toEqual({
      sensor_field: 'temperatura',
      operator: '>',
      threshold: 55,
      action_type: 'downlink',
      notification_contact_ids: [],
    });
  });

  it('adds email recipients as chips in the rule form', async () => {
    const user = userEvent.setup();
    let created: { notification_contact_ids?: string[] } | undefined;
    server.use(
      http.get('*/api/v1/rules', () => HttpResponse.json([])),
      http.post('*/api/v1/rules', async ({ request }) => {
        created = (await request.json()) as {
          notification_contact_ids?: string[];
        };
        return HttpResponse.json({ id: 'rule-1', ...created }, { status: 201 });
      }),
    );

    renderPage();

    const appOption = await screen.findByRole('option', {
      name: 'Organização Alfa / App Sensores',
    });
    await user.selectOptions(screen.getByLabelText('Aplicação'), appOption);
    await user.selectOptions(screen.getByLabelText('Ação'), 'email');

    const chipInput = await screen.findByPlaceholderText('Digite um e-mail');
    await user.type(chipInput, 'ops@example.com{Enter}');
    expect(await screen.findByText('ops@example.com')).toBeInTheDocument();

    const fieldOption = await screen.findByRole('option', {
      name: 'Temperatura (°C)',
    });
    await user.selectOptions(
      screen.getByLabelText('Campo do sensor'),
      fieldOption,
    );
    const threshold = screen.getByLabelText('Limite');
    await user.clear(threshold);
    await user.type(threshold, '40');

    await user.click(screen.getByRole('button', { name: 'Criar regra' }));

    await waitFor(() => expect(created).toBeDefined());
    expect(created?.notification_contact_ids).toHaveLength(1);
  });

  it('deletes a rule after confirming', async () => {
    const user = userEvent.setup();
    const stored = [
      {
        id: 'rule-1',
        application_id: 'app-1',
        sensor_field: 'temperatura',
        operator: '>',
        threshold: 40,
        action_type: 'downlink',
      },
    ];
    let deletedId = '';
    server.use(
      http.get('*/api/v1/rules', () => HttpResponse.json(stored)),
      http.delete('*/api/v1/rules/:rule_id', ({ params }) => {
        deletedId = String(params.rule_id);
        stored.splice(0, stored.length);
        return new HttpResponse(null, { status: 204 });
      }),
    );

    renderPage();

    expect(await screen.findByText('temperatura')).toBeInTheDocument();
    await user.click(screen.getByRole('button', { name: 'Excluir' }));

    const dialog = await screen.findByRole('dialog');
    await user.click(within(dialog).getByRole('button', { name: 'Excluir' }));

    expect(
      await screen.findByText('Nenhuma regra cadastrada'),
    ).toBeInTheDocument();
    expect(deletedId).toBe('rule-1');
  });
});
