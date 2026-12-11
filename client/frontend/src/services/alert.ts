import { api } from './api';
import { fetchAllPages } from './pagination';

export interface AlertEvent {
  alert_id: string;
  rule_id: string;
  dev_eui: string;
  triggered_at: string;
  message: string;
}

interface AlertApiItem {
  id?: string | null;
  alert_id?: string | null;
  rule_id: string;
  dev_eui: string;
  triggered_at: string;
  message: string;
}

export interface AlertListOptions {
  /** Cancela a listagem (inclusive o carregamento de páginas seguintes). */
  signal?: AbortSignal;
}

/**
 * Normaliza o identificador aceito pelo contrato (`id`) e pelo formato legado
 * (`alert_id`). Registros sem identificador são descartados: uma key React
 * vazia geraria linhas indistinguíveis e duplicadas.
 */
function normalize(item: AlertApiItem): AlertEvent | null {
  const alertId = (item.alert_id || item.id || '').trim();
  if (!alertId) return null;

  return {
    alert_id: alertId,
    rule_id: item.rule_id,
    dev_eui: item.dev_eui,
    triggered_at: item.triggered_at,
    message: item.message,
  };
}

/** Ordena por `triggered_at` desc pré-calculando o timestamp de cada item. */
export function sortAlertsDesc(items: AlertEvent[]): AlertEvent[] {
  return items
    .map((item) => ({ item, time: Date.parse(item.triggered_at) }))
    .sort((a, b) => {
      const left = Number.isNaN(a.time) ? Number.NEGATIVE_INFINITY : a.time;
      const right = Number.isNaN(b.time) ? Number.NEGATIVE_INFINITY : b.time;
      return right - left;
    })
    .map(({ item }) => item);
}

export const alertService = {
  list: async (options: AlertListOptions = {}): Promise<AlertEvent[]> => {
    const items = await fetchAllPages(async (skip, limit) => {
      const response = await api.get<AlertApiItem[]>('/alerts', {
        params: { skip, limit },
        signal: options.signal,
      });
      return response.data;
    });

    const normalized = items
      .map(normalize)
      .filter((item): item is AlertEvent => item !== null);
    return sortAlertsDesc(normalized);
  },
};
