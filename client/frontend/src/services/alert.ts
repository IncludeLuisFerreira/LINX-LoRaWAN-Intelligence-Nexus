import { api } from './api';
import { PAGE_SIZE, fetchAllPages } from './pagination';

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

function asAlertArray(data: unknown): AlertApiItem[] {
  if (!Array.isArray(data)) {
    throw new Error('Resposta inválida do servidor ao listar alertas.');
  }
  return data as AlertApiItem[];
}

/**
 * Normaliza o identificador canônico do contrato (`id`), aceitando o formato
 * legado (`alert_id`) como fallback. Registros sem identificador são
 * descartados: uma key React vazia geraria linhas indistinguíveis e duplicadas.
 */
function normalize(item: AlertApiItem): AlertEvent | null {
  const alertId = item.id?.trim() || item.alert_id?.trim() || '';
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

/** Maior `triggered_at` válido da lista (a lista chega ordenada desc). */
export function latestTriggeredAt(items: AlertEvent[]): string | undefined {
  for (const item of items) {
    if (!Number.isNaN(Date.parse(item.triggered_at))) {
      return item.triggered_at;
    }
  }
  return undefined;
}

function toAlerts(items: AlertApiItem[]): AlertEvent[] {
  const normalized = items
    .map(normalize)
    .filter((item): item is AlertEvent => item !== null);
  return sortAlertsDesc(normalized);
}

function isAtOrAfter(value: string, since: string): boolean {
  const time = Date.parse(value);
  const cursor = Date.parse(since);
  if (Number.isNaN(time) || Number.isNaN(cursor)) return false;
  return time >= cursor;
}

async function requestPage(
  params: Record<string, string | number>,
  options: AlertListOptions,
): Promise<AlertApiItem[]> {
  const response = await api.get<unknown>('/alerts', {
    params,
    signal: options.signal,
  });
  return asAlertArray(response.data);
}

export const alertService = {
  /**
   * Carga completa do histórico (todas as páginas). Usada apenas no mount e
   * no `reload`; o polling incremental usa `listSince`.
   */
  list: async (options: AlertListOptions = {}): Promise<AlertEvent[]> => {
    const items = await fetchAllPages(async (skip, limit) =>
      requestPage({ skip, limit }, options),
    );
    return toAlerts(items);
  },

  /**
   * Poll incremental: uma única requisição com `since` (inclusive, para não
   * perder alertas com o mesmo timestamp do cursor). Evita baixar todo o
   * histórico a cada ciclo de polling.
   */
  listSince: async (
    since: string,
    options: AlertListOptions = {},
  ): Promise<AlertEvent[]> => {
    const items = await requestPage(
      { since, skip: 0, limit: PAGE_SIZE },
      options,
    );
    return toAlerts(
      items.filter((item) => isAtOrAfter(item.triggered_at, since)),
    );
  },
};
