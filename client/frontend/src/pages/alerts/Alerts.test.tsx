import {
  afterAll,
  afterEach,
  beforeAll,
  beforeEach,
  describe,
  expect,
  it,
  vi,
} from 'vitest';
import { act, fireEvent, render, screen, within } from '@testing-library/react';
import { MemoryRouter } from 'react-router-dom';
import { http, HttpResponse } from 'msw';
import { setupServer } from 'msw/node';
import { handlers } from '../../mocks/handlers';
import { api } from '../../services/api';
import {
  ALERTS_MAX_CONSECUTIVE_FAILURES,
  ALERTS_POLL_INTERVAL_MS,
} from '../../hooks/useAlerts';
import Alerts from './Alerts';

const server = setupServer(...handlers);

beforeAll(() => server.listen({ onUnhandledRequest: 'error' }));
beforeEach(() => {
  vi.useFakeTimers();
  localStorage.clear();
});
afterEach(() => {
  server.resetHandlers();
  vi.restoreAllMocks();
  vi.useRealTimers();
});
afterAll(() => server.close());

interface AlertFixture {
  id: string;
  rule_id: string;
  dev_eui: string;
  triggered_at: string;
  message: string;
}

const oldAlert: AlertFixture = {
  id: 'alert-old',
  rule_id: 'rule-1',
  dev_eui: '0011223344556677',
  triggered_at: '2026-01-01T10:00:00Z',
  message: 'alerta antigo',
};

const newAlert: AlertFixture = {
  id: 'alert-new',
  rule_id: 'rule-1',
  dev_eui: '8899aabbccddeeff',
  triggered_at: '2026-01-01T12:00:00Z',
  message: 'alerta novo',
};

interface AlertsHandlerOptions {
  onRequest?: (url: URL) => void;
  fail?: () => boolean;
}

/**
 * Handler que segue o contrato do stub: sem `since` retorna o histórico em
 * ordem desc; com `since` retorna os alertas mais novos em ordem asc. Assim os
 * testes exercitam o polling incremental de verdade, e não só o mock.
 */
function alertsHandler(
  list: () => AlertFixture[],
  options: AlertsHandlerOptions = {},
) {
  return http.get('*/api/v1/alerts', ({ request }) => {
    const url = new URL(request.url);
    options.onRequest?.(url);

    if (options.fail?.()) {
      return HttpResponse.json(
        { detail: 'backend indisponível' },
        { status: 500 },
      );
    }

    const params = url.searchParams;
    const skip = Number(params.get('skip') ?? '0');
    const limit = Number(params.get('limit') ?? '100');
    const since = params.get('since');

    let items = list();
    if (since) {
      const sinceTime = Date.parse(since);
      items = items.filter(
        (item) => Date.parse(item.triggered_at) >= sinceTime,
      );
      items.sort(
        (a, b) => Date.parse(a.triggered_at) - Date.parse(b.triggered_at),
      );
    } else {
      items = [...items].sort(
        (a, b) => Date.parse(b.triggered_at) - Date.parse(a.triggered_at),
      );
    }

    return HttpResponse.json(items.slice(skip, skip + limit));
  });
}

function renderPage() {
  return render(
    <MemoryRouter>
      <Alerts />
    </MemoryRouter>,
  );
}

// O polling usa setTimeout recursivo. Como o MSW resolve via microtasks, cada
// `advanceTimersByTimeAsync(0)` abaixo também drena a resposta antes das
// asserções; sem esse flush o DOM ainda mostra o spinner.
async function settle() {
  await act(async () => {
    await vi.advanceTimersByTimeAsync(0);
  });
}

async function advance(ms: number) {
  await act(async () => {
    await vi.advanceTimersByTimeAsync(ms);
  });
}

describe('Alerts', () => {
  it('exibe as cinco colunas e ordena por triggered_at desc', async () => {
    server.use(alertsHandler(() => [oldAlert, newAlert]));

    renderPage();
    await settle();

    for (const header of [
      'Alert ID',
      'Rule ID',
      'DevEUI',
      'Disparado em',
      'Mensagem',
    ]) {
      expect(
        screen.getByRole('columnheader', { name: header }),
      ).toBeInTheDocument();
    }

    const rows = screen.getAllByRole('row');
    expect(rows).toHaveLength(3);
    expect(within(rows[1]).getByText('alerta novo')).toBeInTheDocument();
    expect(within(rows[2]).getByText('alerta antigo')).toBeInTheDocument();
  });

  it('exibe o estado vazio quando não há alertas', async () => {
    server.use(alertsHandler(() => []));

    renderPage();
    await settle();

    expect(screen.getByText('Nenhum alerta disparado')).toBeInTheDocument();
  });

  it('exibe o spinner durante a carga inicial', async () => {
    let resolveRequest!: () => void;
    server.use(
      http.get('*/api/v1/alerts', async () => {
        await new Promise<void>((resolve) => {
          resolveRequest = resolve;
        });
        return HttpResponse.json([oldAlert]);
      }),
    );

    renderPage();
    await settle();

    expect(
      screen.getByRole('status', { name: 'Carregando' }),
    ).toBeInTheDocument();

    resolveRequest();
    await settle();

    expect(screen.getByText('alerta antigo')).toBeInTheDocument();
    expect(
      screen.queryByRole('status', { name: 'Carregando' }),
    ).not.toBeInTheDocument();
  });

  it('exibe o erro inicial e permite tentar novamente', async () => {
    let fail = true;
    server.use(
      alertsHandler(() => [oldAlert], {
        fail: () => fail,
      }),
    );

    renderPage();
    await settle();

    expect(screen.getByRole('alert')).toHaveTextContent('backend indisponível');

    fail = false;
    fireEvent.click(screen.getByRole('button', { name: 'Tentar novamente' }));
    await settle();

    expect(screen.getByText('alerta antigo')).toBeInTheDocument();
    expect(screen.queryByRole('alert')).not.toBeInTheDocument();
  });

  it('limpa o erro inicial quando a nova consulta retorna vazio', async () => {
    let fail = true;
    server.use(
      alertsHandler(() => [], {
        fail: () => fail,
      }),
    );

    renderPage();
    await settle();
    expect(screen.getByRole('alert')).toHaveTextContent('backend indisponível');

    fail = false;
    fireEvent.click(screen.getByRole('button', { name: 'Tentar novamente' }));
    await settle();

    expect(screen.getByText('Nenhum alerta disparado')).toBeInTheDocument();
    expect(screen.queryByRole('alert')).not.toBeInTheDocument();
  });

  it('busca novos alertas de forma incremental a cada 5s', async () => {
    const alerts: AlertFixture[] = [oldAlert];
    const requestedUrls: URL[] = [];
    server.use(
      alertsHandler(() => alerts, {
        onRequest: (url) => requestedUrls.push(url),
      }),
    );

    renderPage();
    await settle();

    expect(screen.getByText('alerta antigo')).toBeInTheDocument();
    expect(requestedUrls).toHaveLength(1);
    expect(requestedUrls[0].searchParams.get('since')).toBeNull();

    alerts.push(newAlert);
    await advance(ALERTS_POLL_INTERVAL_MS);
    await settle();

    expect(screen.getByText('alerta novo')).toBeInTheDocument();
    expect(screen.getAllByText('alerta antigo')).toHaveLength(1);
    expect(requestedUrls).toHaveLength(2);
    expect(requestedUrls[1].searchParams.get('since')).toBe(
      oldAlert.triggered_at,
    );
  });

  it('avisa quando o polling falha, para após 3 falhas e retoma no reload', async () => {
    let fail = false;
    const requestedUrls: URL[] = [];
    server.use(
      alertsHandler(() => [oldAlert], {
        fail: () => fail,
        onRequest: (url) => requestedUrls.push(url),
      }),
    );

    renderPage();
    await settle();
    expect(screen.getByText('alerta antigo')).toBeInTheDocument();

    fail = true;
    for (
      let failure = 0;
      failure < ALERTS_MAX_CONSECUTIVE_FAILURES;
      failure += 1
    ) {
      await advance(ALERTS_POLL_INTERVAL_MS);
      await settle();
    }

    expect(screen.getByRole('alert')).toHaveTextContent(
      'Dados desatualizados: backend indisponível',
    );
    expect(screen.getByText('alerta antigo')).toBeInTheDocument();
    expect(requestedUrls).toHaveLength(1 + ALERTS_MAX_CONSECUTIVE_FAILURES);

    await advance(ALERTS_POLL_INTERVAL_MS * 2);
    await settle();
    expect(requestedUrls).toHaveLength(1 + ALERTS_MAX_CONSECUTIVE_FAILURES);

    fail = false;
    fireEvent.click(screen.getByRole('button', { name: 'Tentar novamente' }));
    await settle();

    expect(screen.getByText('alerta antigo')).toBeInTheDocument();
    expect(screen.queryByRole('alert')).not.toBeInTheDocument();
    expect(requestedUrls).toHaveLength(2 + ALERTS_MAX_CONSECUTIVE_FAILURES);
  });

  it('aborta a requisição em voo ao desmontar', async () => {
    const getSpy = vi.spyOn(api, 'get');
    server.use(
      http.get('*/api/v1/alerts', () => new Promise<Response>(() => {})),
    );

    const { unmount } = renderPage();
    await settle();

    const signal = getSpy.mock.calls[0]?.[1]?.signal as AbortSignal | undefined;
    expect(signal?.aborted).toBe(false);

    unmount();

    expect(signal?.aborted).toBe(true);
  });

  it('para o polling após o unmount', async () => {
    const requestedUrls: URL[] = [];
    server.use(
      alertsHandler(() => [], {
        onRequest: (url) => requestedUrls.push(url),
      }),
    );

    const { unmount } = renderPage();
    await settle();
    expect(requestedUrls).toHaveLength(1);

    unmount();
    await advance(ALERTS_POLL_INTERVAL_MS * 3);

    expect(requestedUrls).toHaveLength(1);
  });

  it('marca alerta como lido ao clicar na linha', async () => {
    server.use(alertsHandler(() => [newAlert]));

    renderPage();
    await settle();

    const row = screen.getAllByRole('row')[1];
    expect(within(row).getByLabelText('Alerta não lido')).toBeInTheDocument();

    fireEvent.click(row);

    expect(within(row).getByLabelText('Alerta lido')).toBeInTheDocument();
    expect(localStorage.getItem('linx:alerts:read')).toContain(newAlert.id);
  });

  it('marca todos como lidos pelo botão', async () => {
    server.use(alertsHandler(() => [oldAlert, newAlert]));

    renderPage();
    await settle();

    fireEvent.click(
      screen.getByRole('button', { name: 'Marcar todos como lidos' }),
    );

    expect(screen.queryAllByLabelText('Alerta não lido')).toHaveLength(0);
    expect(screen.getAllByLabelText('Alerta lido')).toHaveLength(2);
  });
});
