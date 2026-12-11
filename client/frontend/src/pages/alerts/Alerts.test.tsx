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
import Alerts from './Alerts';

const server = setupServer(...handlers);

beforeAll(() => server.listen({ onUnhandledRequest: 'error' }));
beforeEach(() => vi.useFakeTimers());
afterEach(() => {
  server.resetHandlers();
  vi.useRealTimers();
});
afterAll(() => server.close());

const oldAlert = {
  id: 'alert-old',
  rule_id: 'rule-1',
  dev_eui: '0011223344556677',
  triggered_at: '2026-01-01T10:00:00Z',
  message: 'alerta antigo',
};

const newAlert = {
  id: 'alert-new',
  rule_id: 'rule-1',
  dev_eui: '8899aabbccddeeff',
  triggered_at: '2026-01-01T12:00:00Z',
  message: 'alerta novo',
};

function renderPage() {
  return render(
    <MemoryRouter>
      <Alerts />
    </MemoryRouter>,
  );
}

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
    server.use(
      http.get('*/api/v1/alerts', () =>
        HttpResponse.json([oldAlert, newAlert]),
      ),
    );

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
    server.use(http.get('*/api/v1/alerts', () => HttpResponse.json([])));

    renderPage();
    await settle();

    expect(screen.getByText('Nenhum alerta disparado')).toBeInTheDocument();
  });

  it('exibe o erro inicial e permite tentar novamente', async () => {
    let calls = 0;
    server.use(
      http.get('*/api/v1/alerts', () => {
        calls += 1;
        return calls === 1
          ? HttpResponse.json({ detail: 'falha ao listar' }, { status: 500 })
          : HttpResponse.json([oldAlert]);
      }),
    );

    renderPage();
    await settle();

    expect(screen.getByRole('alert')).toHaveTextContent('falha ao listar');

    fireEvent.click(screen.getByRole('button', { name: 'Tentar novamente' }));
    await settle();

    expect(screen.getByText('alerta antigo')).toBeInTheDocument();
    expect(screen.queryByRole('alert')).not.toBeInTheDocument();
  });

  it('limpa o erro inicial quando a nova consulta retorna vazio', async () => {
    let calls = 0;
    server.use(
      http.get('*/api/v1/alerts', () => {
        calls += 1;
        return calls === 1
          ? HttpResponse.json({ detail: 'falha ao listar' }, { status: 500 })
          : HttpResponse.json([]);
      }),
    );

    renderPage();
    await settle();
    expect(screen.getByRole('alert')).toHaveTextContent('falha ao listar');

    fireEvent.click(screen.getByRole('button', { name: 'Tentar novamente' }));
    await settle();

    expect(screen.getByText('Nenhum alerta disparado')).toBeInTheDocument();
    expect(screen.queryByRole('alert')).not.toBeInTheDocument();
  });

  it('busca novos alertas a cada 5s', async () => {
    let calls = 0;
    server.use(
      http.get('*/api/v1/alerts', () => {
        calls += 1;
        return HttpResponse.json(
          calls === 1 ? [oldAlert] : [newAlert, oldAlert],
        );
      }),
    );

    renderPage();
    await settle();

    expect(screen.getByText('alerta antigo')).toBeInTheDocument();
    expect(screen.queryByText('alerta novo')).not.toBeInTheDocument();

    await advance(5000);
    await settle();

    expect(screen.getByText('alerta novo')).toBeInTheDocument();
    expect(calls).toBe(2);
  });

  it('mantém a última lista válida e avisa quando o polling falha', async () => {
    let calls = 0;
    server.use(
      http.get('*/api/v1/alerts', () => {
        calls += 1;
        return calls === 1
          ? HttpResponse.json([oldAlert])
          : HttpResponse.json(
              { detail: 'backend indisponível' },
              { status: 500 },
            );
      }),
    );

    renderPage();
    await settle();
    expect(screen.getByText('alerta antigo')).toBeInTheDocument();

    await advance(5000);
    await settle();

    expect(screen.getByRole('alert')).toHaveTextContent(
      'Dados desatualizados: backend indisponível',
    );
    expect(screen.getByText('alerta antigo')).toBeInTheDocument();
  });

  it('para o polling após o unmount', async () => {
    let calls = 0;
    server.use(
      http.get('*/api/v1/alerts', () => {
        calls += 1;
        return HttpResponse.json([]);
      }),
    );

    const { unmount } = renderPage();
    await settle();
    expect(calls).toBe(1);

    unmount();
    await advance(15000);

    expect(calls).toBe(1);
  });
});
