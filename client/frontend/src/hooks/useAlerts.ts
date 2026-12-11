import { useCallback, useEffect, useState } from 'react';
import { getErrorMessage } from '../services/api';
import { alertService, type AlertEvent } from '../services/alert';

/** Critério do Sprint 6: o alerta deve aparecer em até 5s. */
export const ALERTS_POLL_INTERVAL_MS = 5000;

/**
 * Número de falhas consecutivas que interrompem o polling automático. A lista
 * anterior continua visível com o aviso de dados desatualizados e o usuário
 * pode retomar manualmente.
 */
export const ALERTS_MAX_CONSECUTIVE_FAILURES = 3;

export interface AlertsState {
  rows: AlertEvent[];
  /** Erro da última consulta; limpo em qualquer sucesso. */
  error: string;
  loading: boolean;
  reload: () => void;
}

/**
 * Carrega os alertas imediatamente e agenda o próximo tick só após a
 * conclusão do anterior (`setTimeout` recursivo). Isso evita requisições
 * sobrepostas e respostas fora de ordem mesmo quando o axios retenta um GET.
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

    const scheduleNext = () => {
      if (!active || stopped) return;
      timer = setTimeout(() => {
        void poll();
      }, intervalMs);
    };

    const poll = async () => {
      if (!active || stopped) return;

      controller = new AbortController();
      const current = controller;

      try {
        const items = await alertService.list({ signal: current.signal });
        if (!active) return;

        failures = 0;
        setRows(items);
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
      }

      if (!current.signal.aborted) scheduleNext();
    };

    void poll();

    return () => {
      active = false;
      if (timer !== undefined) clearTimeout(timer);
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
