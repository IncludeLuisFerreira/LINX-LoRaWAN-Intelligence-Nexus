import { api } from './api';

export interface TelemetryItem {
  time: string;
  dev_eui: string;
  payload: Record<string, unknown>;
  rssi: number | null;
  snr: number | null;
  app_id: string | null;
  event_type: string;
}

export interface TelemetryHistory {
  items: TelemetryItem[];
  next_cursor: string | null;
}

export interface TelemetryPoint {
  time: string;
  value: number;
}

export interface HistoryQuery {
  limit?: number;
  before?: string;
}

export const DEFAULT_TELEMETRY_LIMIT = 100;

export const telemetryService = {
  history: async (
    devEui: string,
    query: HistoryQuery = {},
  ): Promise<TelemetryHistory> => {
    const response = await api.get<TelemetryHistory>('/telemetry', {
      params: {
        dev_eui: devEui,
        limit: query.limit ?? DEFAULT_TELEMETRY_LIMIT,
        before: query.before,
      },
    });
    return response.data;
  },
};

/** Tamanho de página usado ao varrer o histórico (o backend aceita até 1000). */
export const HISTORY_PAGE_LIMIT = 200;
/** Teto de páginas por consulta: evita varrer o histórico inteiro sem limite. */
export const MAX_HISTORY_PAGES = 20;

export interface HistoryWindow {
  items: TelemetryItem[];
  /** `true` quando a janela pedida não foi coberta integralmente. */
  truncated: boolean;
}

export interface HistoryWindowQuery {
  from?: string;
  to?: string;
  limit?: number;
  maxPages?: number;
}

/**
 * Monta a janela de histórico de um device usando a paginação cursor-based do
 * backend (`before`). O endpoint não aceita `from`/`to`, então a varredura
 * desce no tempo até o item mais antigo alcançar o limite inferior pedido
 * (`from`, ou `to` quando só o fim foi informado). O filtro de intervalo em si
 * continua no cliente (`filterItemsByRange`).
 */
export async function fetchHistoryWindow(
  devEui: string,
  query: HistoryWindowQuery = {},
): Promise<HistoryWindow> {
  const limit = query.limit ?? HISTORY_PAGE_LIMIT;
  const maxPages = query.maxPages ?? MAX_HISTORY_PAGES;
  const fromMs = query.from ? Date.parse(query.from) : Number.NaN;
  const toMs = query.to ? Date.parse(query.to) : Number.NaN;
  const lowerBoundMs = Number.isNaN(fromMs) ? toMs : fromMs;

  const items: TelemetryItem[] = [];
  const seen = new Set<string>();
  // Com um fim definido, começa a varredura nele (o cursor é exclusivo, então
  // recua 1 ms para manter o dia final inclusivo) e evita baixar eventos mais
  // recentes que o período pedido.
  let before: string | undefined = Number.isNaN(toMs)
    ? undefined
    : new Date(toMs + 1).toISOString();

  for (let page = 0; page < maxPages; page += 1) {
    const result = await telemetryService.history(devEui, { limit, before });
    for (const item of result.items) {
      const key = telemetryItemKey(item);
      if (seen.has(key)) continue;
      seen.add(key);
      items.push(item);
    }

    if (result.items.length === 0) {
      return { items, truncated: false };
    }

    if (Number.isNaN(lowerBoundMs)) {
      // Sem período selecionado, "histórico" significa os N eventos mais
      // recentes; avisamos quando ainda existe passado não carregado.
      return { items, truncated: result.next_cursor !== null };
    }

    const oldest = result.items[result.items.length - 1];
    const oldestMs = Date.parse(oldest.time);
    if (!Number.isNaN(oldestMs) && oldestMs <= lowerBoundMs) {
      return { items, truncated: false };
    }

    if (!result.next_cursor) {
      return { items, truncated: false };
    }
    if (page === maxPages - 1) {
      return { items, truncated: true };
    }
    before = result.next_cursor;
  }

  return { items, truncated: true };
}

/** Chave estável do instante: epoch em ms quando parseável, senão o texto cru.
 * Normaliza o mesmo momento escrito de formas diferentes (`...Z` vs `...+00:00`),
 * que REST e WebSocket podem produzir, para que o dedupe não deixe duplicata passar. */
function timeKey(time: string): string {
  const ms = Date.parse(time);
  return Number.isNaN(ms) ? time : String(ms);
}

/** Identidade canônica de um evento de telemetria. */
export function telemetryItemKey(
  item: Pick<TelemetryItem, 'dev_eui' | 'time' | 'event_type'>,
): string {
  return `${item.dev_eui}|${timeKey(item.time)}|${item.event_type}`;
}

/** Chaves numéricas presentes no payload dos itens, na ordem de aparição. */
export function numericMetrics(items: TelemetryItem[]): string[] {
  const keys = new Set<string>();
  for (const item of items) {
    for (const [key, value] of Object.entries(item.payload ?? {})) {
      if (typeof value === 'number' && Number.isFinite(value)) keys.add(key);
    }
  }
  return [...keys];
}

/** Filtra itens por janela de tempo [from, to] (ISO). Limites ausentes são ignorados. */
export function filterItemsByRange(
  items: TelemetryItem[],
  from?: string,
  to?: string,
): TelemetryItem[] {
  const fromMs = from ? Date.parse(from) : NaN;
  const toMs = to ? Date.parse(to) : NaN;
  return items.filter((item) => {
    const ms = Date.parse(item.time);
    if (Number.isNaN(ms)) return false;
    if (!Number.isNaN(fromMs) && ms < fromMs) return false;
    if (!Number.isNaN(toMs) && ms > toMs) return false;
    return true;
  });
}

/** Converte itens de telemetria em série `{ time, value }` ordenada por tempo. */
export function buildSeries(
  items: TelemetryItem[],
  metric: string,
): TelemetryPoint[] {
  return items
    .map((item) => ({ time: item.time, value: item.payload?.[metric] }))
    .filter(
      (point): point is TelemetryPoint =>
        typeof point.value === 'number' && Number.isFinite(point.value),
    )
    .sort((a, b) => new Date(a.time).getTime() - new Date(b.time).getTime());
}

export interface WsTicket {
  ticket: string;
  expires_in: number;
}

/** Solicita ticket efêmero (type=ws) para o app autenticado. */
export async function fetchWsTicket(appId: string): Promise<string> {
  const response = await api.post<WsTicket>('/auth/ws-ticket', {
    app_id: appId,
  });
  return response.data.ticket;
}

/** URL absoluta do WebSocket de telemetria para o app. */
export function buildTelemetrySocketUrl(
  appId: string,
  ticket?: string,
): string {
  const base = import.meta.env.VITE_WS_URL;
  const prefix =
    base && base.trim() !== ''
      ? base.replace(/\/$/, '')
      : `${window.location.protocol === 'https:' ? 'wss:' : 'ws:'}//${window.location.host}`;
  const url = `${prefix}/ws/telemetry/${appId}`;
  return ticket ? `${url}?ticket=${encodeURIComponent(ticket)}` : url;
}

/** Valida e normaliza uma mensagem recebida do WebSocket. */
export function parseTelemetryMessage(raw: unknown): TelemetryItem | null {
  let data: unknown = raw;
  if (typeof raw === 'string') {
    try {
      data = JSON.parse(raw);
    } catch {
      return null;
    }
  }
  if (typeof data !== 'object' || data === null) return null;
  const record = data as Record<string, unknown>;
  const { time, dev_eui, payload } = record;
  if (typeof time !== 'string' || typeof dev_eui !== 'string') return null;
  if (typeof payload !== 'object' || payload === null) return null;
  return {
    time,
    dev_eui,
    payload: payload as Record<string, unknown>,
    rssi: typeof record.rssi === 'number' ? record.rssi : null,
    snr: typeof record.snr === 'number' ? record.snr : null,
    app_id: typeof record.app_id === 'string' ? record.app_id : '',
    event_type: typeof record.event_type === 'string' ? record.event_type : '',
  };
}

/** Anexa um item deduplicando por (dev_eui, time, event_type), ordenado por time. */
export function appendItem(
  items: TelemetryItem[],
  item: TelemetryItem,
): TelemetryItem[] {
  const key = telemetryItemKey(item);
  const exists = items.some((current) => telemetryItemKey(current) === key);
  if (exists) return items;
  return [...items, item].sort(
    (a, b) => Date.parse(a.time) - Date.parse(b.time),
  );
}

/** Mantém só os `limit` itens mais recentes (a lista entra ordenada por time).
 * Retorna a mesma referência quando já está dentro do limite. */
export function capItems(
  items: TelemetryItem[],
  limit: number,
): TelemetryItem[] {
  return items.length > limit ? items.slice(-limit) : items;
}

export interface SeriesInput {
  key: string;
  label: string;
  data: TelemetryPoint[];
}

/**
 * Mescla várias séries em linhas indexadas por `time`, com uma chave por série.
 * Pontos de séries diferentes no mesmo instante ocupam a mesma linha.
 */
export function mergeSeries(
  series: SeriesInput[],
): Record<string, number | string>[] {
  const rows = new Map<string, Record<string, number | string>>();
  for (const entry of series) {
    for (const point of entry.data) {
      const row = rows.get(point.time) ?? { time: point.time };
      row[entry.key] = point.value;
      rows.set(point.time, row);
    }
  }
  return [...rows.values()].sort(
    (a, b) =>
      new Date(String(a.time)).getTime() - new Date(String(b.time)).getTime(),
  );
}
