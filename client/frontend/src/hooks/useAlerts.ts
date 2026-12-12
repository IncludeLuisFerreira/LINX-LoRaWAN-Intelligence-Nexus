import { useCallback, useEffect, useState } from 'react';
import { getErrorMessage } from '../services/api';
import {
  alertService,
  latestTriggeredAt,
  sortAlertsDesc,
  type AlertEvent,
} from '../services/alert';

/** Critério do Sprint 6: o alerta deve aparecer em até 5s. */
export const ALERTS_POLL_INTERVAL_MS = 5000;

/**
 * Número de falhas consecutivas que interrompem o polling automático. A lista
 * anterior continua visível com o aviso de dados desatualizados e o usuário
 * pode retomar manualmente ou ao voltar o foco para a aba.
 */
export const ALERTS_MAX_CONSECUTIVE_FAILURES = 3;

export interface AlertsState {
  rows: AlertEvent[];
  /** Erro da última consulta; limpo em qualquer sucesso. */
  error: string;
  loading: boolean;
  reload: () => void;
}

function sameAlert(a: AlertEvent, b: AlertEvent): boolean {
  return (
    a.alert_id === b.alert_id &&
    a.rule_id === b.rule_id &&
    a.dev_eui === b.dev_eui &&
    a.triggered_at === b.triggered_at &&
    a.message === b.message
  );
}

/**
 * Mescla os alertas incrementais na lista atual, deduplicando por `alert_id`.
 * Se nada mudou, devolve a mesma referência para o React não re-renderizar a
 * tabela a cada tick sem novidade.
 */
function mergeAlerts(
  current: AlertEvent[],
  incoming: AlertEvent[],
): AlertEvent[] {
  if (incoming.length === 0) return current;

  const byId = new Map(current.map((row) => [row.alert_id, row]));
  let changed = false;

  for (const row of incoming) {
    const existing = byId.get(row.alert_id);
    if (!existing || !sameAlert(existing, row)) {
      byId.set(row.alert_id, row);
      changed = true;
    }
  }

  return changed ? sortAlertsDesc([...byId.values()]) : current;
}

function isLater(candidate: string, current: string): boolean {
  const next = Date.parse(candidate);
  const previous = Date.parse(current);
  return !Number.isNaN(next) && !Number.isNaN(previous) && next > previous;
}

/**
 * Carrega os alertas imediatamente e agenda o próximo tick só após a
 * conclusão do anterior (`setTimeout` recursivo), ancorado no início do ciclo
 * para o período não crescer com a duração do fetch.
 *
 * A carga inicial/reload baixa o histórico completo; o polling usa
 * `alertService.listSince` (uma única requisição com cursor `since`), então o
 * custo por ciclo não cresce com o tamanho da tabela append-only.
 *
 * O `AbortController` cancela a requisição em andamento ao desmontar.
 */
export function useAlerts(
  intervalMs: number = ALERTS_POLL_INTERVAL_MS,
): AlertsState {
  const [rows, setRows] = useState<AlertEvent[]>([]);
  const [error, setError] = useState('');
  const [loading, setLoading] = useState(true);
  const [version, setVersion] = useState(0);

  useEffect(() => {
    let active = true;
    let timer: ReturnType<typeof setTimeout> | undefined;
    let controller: AbortController | undefined;
    let failures = 0;
    let stopped = false;
    let inFlight = false;
    let hydrated = false;
    let cursor: string | undefined;

    const clearTimer = () => {
      if (timer !== undefined) {
        clearTimeout(timer);
        timer = undefined;
      }
    };

    const scheduleNext = (startedAt: number) => {
      if (!active || stopped) return;
      const elapsed = Date.now() - startedAt;
      const delay = Math.max(0, intervalMs - elapsed);
      timer = setTimeout(() => {
        void poll();
      }, delay);
    };

    const poll = async () => {
      if (!active || stopped || inFlight) return;

      inFlight = true;
      const startedAt = Date.now();
      controller = new AbortController();
      const current = controller;

      try {
        if (!hydrated || !cursor) {
          const items = await alertService.list({ signal: current.signal });
          if (!active) return;

          cursor = latestTriggeredAt(items);
          hydrated = true;
          setRows(items);
        } else {
          const items = await alertService.listSince(cursor, {
            signal: current.signal,
          });
          if (!active) return;

          const nextCursor = latestTriggeredAt(items);
          if (nextCursor && isLater(nextCursor, cursor)) {
            cursor = nextCursor;
          }
          setRows((previous) => mergeAlerts(previous, items));
        }

        failures = 0;
        setError('');
        setLoading(false);
      } catch (err) {
        if (!active || current.signal.aborted) return;

        failures += 1;
        setError(getErrorMessage(err));
        setLoading(false);

        if (failures >= ALERTS_MAX_CONSECUTIVE_FAILURES) {
          stopped = true;
          return;
        }
      } finally {
        inFlight = false;
      }

      if (!current.signal.aborted) scheduleNext(startedAt);
    };

    // Retoma imediatamente quando a aba volta ao foco: se o polling parou após
    // falhas (ex.: backend reiniciou), não é preciso esperar um clique.
    const refreshOnFocus = () => {
      if (!active || inFlight || document.visibilityState === 'hidden') return;
      failures = 0;
      stopped = false;
      clearTimer();
      void poll();
    };

    const onVisibilityChange = () => {
      if (document.visibilityState === 'visible') refreshOnFocus();
    };

    window.addEventListener('focus', refreshOnFocus);
    document.addEventListener('visibilitychange', onVisibilityChange);
    void poll();

    return () => {
      active = false;
      clearTimer();
      window.removeEventListener('focus', refreshOnFocus);
      document.removeEventListener('visibilitychange', onVisibilityChange);
      controller?.abort();
    };
  }, [intervalMs, version]);

  const reload = useCallback(() => {
    setLoading(true);
    setError('');
    setVersion((value) => value + 1);
  }, []);

  return { rows, error, loading, reload };
}
