import { useCallback, useEffect, useState } from 'react';
import {
  checkAllServices,
  getHealthServices,
  initialHealthState,
  type ServiceHealth,
} from '../services/health';

/** Período padrão de atualização automática da tela de status. */
export const SYSTEM_STATUS_POLL_INTERVAL_MS = 30_000;

export interface SystemStatusState {
  services: ServiceHealth[];
  /** `true` enquanto uma verificação está em andamento. */
  loading: boolean;
  /** Epoch (ms) da última verificação concluída, se houver. */
  lastUpdated: number | null;
  autoRefresh: boolean;
  /** Dispara uma verificação imediata (manual). */
  refresh: () => void;
  setAutoRefresh: (enabled: boolean) => void;
}

/**
 * Consulta o `/health` de todos os serviços em paralelo, imediatamente ao
 * montar e a cada `intervalMs` enquanto `autoRefresh` estiver ligado.
 *
 * O `AbortController` cancela verificações pendentes ao desmontar ou quando um
 * novo ciclo começa (refresh manual/alternância), e `inFlight` impede que o
 * intervalo dispare ciclos sobrepostos se um serviço demorar.
 */
export function useSystemStatus(
  intervalMs: number = SYSTEM_STATUS_POLL_INTERVAL_MS,
): SystemStatusState {
  const [services, setServices] = useState<ServiceHealth[]>(initialHealthState);
  const [loading, setLoading] = useState(true);
  const [lastUpdated, setLastUpdated] = useState<number | null>(null);
  const [autoRefresh, setAutoRefresh] = useState(true);
  const [version, setVersion] = useState(0);

  const refresh = useCallback(() => setVersion((current) => current + 1), []);

  useEffect(() => {
    let active = true;
    let inFlight = false;
    let timer: ReturnType<typeof setTimeout> | undefined;
    let controller = new AbortController();

    const run = async () => {
      if (!active || inFlight) return;
      inFlight = true;
      controller = new AbortController();
      const current = controller;
      setLoading(true);

      try {
        const results = await checkAllServices(
          getHealthServices(),
          current.signal,
        );
        if (!active || current.signal.aborted) return;
        setServices(results);
        setLastUpdated(Date.now());
      } finally {
        inFlight = false;
        if (active) setLoading(false);
      }
    };

    const scheduleNext = () => {
      if (!active || !autoRefresh) return;
      timer = setTimeout(() => {
        void run().finally(scheduleNext);
      }, intervalMs);
    };

    void run().finally(scheduleNext);

    return () => {
      active = false;
      controller.abort();
      if (timer !== undefined) clearTimeout(timer);
    };
  }, [autoRefresh, intervalMs, version]);

  return {
    services,
    loading,
    lastUpdated,
    autoRefresh,
    refresh,
    setAutoRefresh,
  };
}
