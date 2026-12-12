import {
  afterAll,
  afterEach,
  beforeAll,
  describe,
  expect,
  it,
  vi,
} from 'vitest';
import {
  fireEvent,
  render,
  screen,
  waitFor,
  within,
} from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { http, HttpResponse } from 'msw';
import { setupServer } from 'msw/node';
import { handlers } from '../../mocks/handlers';
import History from './History';

const server = setupServer(...handlers);
const base = 'http://localhost:8000/api/v1';

beforeAll(() => server.listen({ onUnhandledRequest: 'error' }));
afterEach(() => server.resetHandlers());
afterAll(() => server.close());

async function firstTenantAndApp(): Promise<{ appId: string }> {
  const tenants = (await (await fetch(`${base}/tenant`)).json()) as {
    id: string;
  }[];
  const apps = (await (
    await fetch(`${base}/tenant/${tenants[0].id}/applications`)
  ).json()) as { id: string }[];
  return { appId: apps[0].id };
}

async function createDevice(appId: string, devEui: string): Promise<void> {
  const response = await fetch(`${base}/devices`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({
      dev_eui: devEui,
      app_id: appId,
      join_eui: '1122334455667788',
      app_key: '00112233445566778899aabbccddeeff',
      device_profile_id: 'profile-test',
    }),
  });
  expect(response.status).toBe(201);
}

function telemetryItem(
  devEui: string,
  time: string,
  payload: Record<string, unknown>,
) {
  return {
    time,
    dev_eui: devEui,
    payload,
    rssi: -70,
    snr: 7,
    app_id: 'app-1',
    event_type: 'up',
  };
}

function telemetryHandler(
  _devEui: string,
  items: ReturnType<typeof telemetryItem>[],
  options: { nextCursor?: string | null; onRequest?: (url: URL) => void } = {},
) {
  return http.get('*/api/v1/telemetry', ({ request }) => {
    options.onRequest?.(new URL(request.url));
    return HttpResponse.json({
      items,
      next_cursor: options.nextCursor ?? null,
    });
  });
}

describe('History', () => {
  it('renders the device history and filters by metric', async () => {
    const devEui = 'aabbccddeeff1501';
    const { appId } = await firstTenantAndApp();
    await createDevice(appId, devEui);
    server.use(
      telemetryHandler(devEui, [
        telemetryItem(devEui, '2026-12-12T10:00:00Z', {
          temperature: 25,
          humidity: 60,
        }),
      ]),
    );

    render(<History />);

    const table = await screen.findByRole('table');
    expect(within(table).getAllByRole('cell', { name: devEui })).toHaveLength(
      2,
    );
    expect(within(table).getAllByRole('row')).toHaveLength(3);

    await userEvent.selectOptions(
      screen.getByLabelText('Métrica'),
      'temperature',
    );

    expect(within(table).getByText('temperature')).toBeInTheDocument();
    expect(within(table).queryByText('humidity')).toBeNull();
    expect(within(table).getAllByRole('row')).toHaveLength(2);
  });

  it('refetches when the date range changes', async () => {
    const devEui = 'aabbccddeeff1502';
    const { appId } = await firstTenantAndApp();
    await createDevice(appId, devEui);
    const urls: URL[] = [];
    server.use(
      telemetryHandler(
        devEui,
        [telemetryItem(devEui, '2026-12-12T10:00:00Z', { temperature: 25 })],
        { onRequest: (url) => urls.push(url) },
      ),
    );

    render(<History />);
    await screen.findByRole('table');
    await waitFor(() => expect(urls.length).toBe(1));

    fireEvent.change(screen.getByLabelText('De'), {
      target: { value: '2026-12-01' },
    });

    await waitFor(() => expect(urls.length).toBe(2));
  });

  it('shows the empty state when the device has no telemetry', async () => {
    const devEui = 'aabbccddeeff1503';
    const { appId } = await firstTenantAndApp();
    await createDevice(appId, devEui);
    server.use(telemetryHandler(devEui, []));

    render(<History />);

    expect(
      await screen.findByText('Sem dados para os filtros'),
    ).toBeInTheDocument();
  });

  it('warns when older events were not loaded', async () => {
    const devEui = 'aabbccddeeff1504';
    const { appId } = await firstTenantAndApp();
    await createDevice(appId, devEui);
    server.use(
      telemetryHandler(
        devEui,
        [telemetryItem(devEui, '2026-12-12T10:00:00Z', { temperature: 25 })],
        { nextCursor: 'older' },
      ),
    );

    render(<History />);

    expect(
      await screen.findByText(/Exibindo apenas os eventos mais recentes/),
    ).toBeInTheDocument();
  });

  it('surfaces a devices error without querying telemetry', async () => {
    const { appId } = await firstTenantAndApp();
    await createDevice(appId, 'aabbccddeeff1505');
    const telemetryCalls = vi.fn();
    server.use(
      http.get('*/api/v1/devices', () =>
        HttpResponse.json({ detail: 'devices boom' }, { status: 500 }),
      ),
      telemetryHandler('aabbccddeeff1505', [], {
        onRequest: telemetryCalls,
      }),
    );

    render(<History />);

    expect(await screen.findByText('devices boom')).toBeInTheDocument();
    expect(telemetryCalls).not.toHaveBeenCalled();
  });

  it('validates an inverted date range before querying', async () => {
    const devEui = 'aabbccddeeff1506';
    const { appId } = await firstTenantAndApp();
    await createDevice(appId, devEui);
    const telemetryCalls = vi.fn();
    server.use(
      telemetryHandler(
        devEui,
        [telemetryItem(devEui, '2026-12-12T10:00:00Z', { temperature: 25 })],
        { onRequest: telemetryCalls },
      ),
    );

    render(<History />);
    await screen.findByRole('table');

    // "De" sozinho ainda é um intervalo válido e refaz a consulta.
    fireEvent.change(screen.getByLabelText('De'), {
      target: { value: '2026-12-20' },
    });
    await waitFor(() => expect(telemetryCalls).toHaveBeenCalledTimes(1));
    telemetryCalls.mockClear();

    // Com o "Até" anterior, o intervalo fica invertido e não dispara consulta.
    fireEvent.change(screen.getByLabelText('Até'), {
      target: { value: '2026-12-01' },
    });

    expect(
      await screen.findByText(
        'A data inicial não pode ser posterior à data final.',
      ),
    ).toBeInTheDocument();
    expect(telemetryCalls).not.toHaveBeenCalled();
  });

  it('surfaces a telemetry error', async () => {
    const devEui = 'aabbccddeeff1507';
    const { appId } = await firstTenantAndApp();
    await createDevice(appId, devEui);
    server.use(
      http.get('*/api/v1/telemetry', () =>
        HttpResponse.json({ detail: 'telemetry boom' }, { status: 500 }),
      ),
    );

    render(<History />);

    expect(await screen.findByText('telemetry boom')).toBeInTheDocument();
  });
});
