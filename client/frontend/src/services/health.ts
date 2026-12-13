import axios from 'axios';
import { getErrorMessage } from './api';

/**
 * Saúde de um serviço exibida na tela "Status do Sistema" (#102).
 *
 * O backend expõe `GET /health` (gateway/identity_api/control_api) e devolve
 * `{ status: "ok" | "degraded", db: boolean }`; o ChirpStack responde 200/OK.
 * Serviços externos ao gateway são configurados por env (agente/ChirpStack) e
 * ficam como "não configurado" quando a URL está vazia.
 */
export type HealthStatus = 'up' | 'down' | 'unknown';

export interface HealthServiceConfig {
  id: string;
  name: string;
  /** URL absoluta ou relativa. Vazia quando o serviço não foi configurado. */
  url: string;
}

export interface ServiceHealth extends HealthServiceConfig {
  status: HealthStatus;
  latencyMs: number | null;
  httpStatus: number | null;
  /** Motivo legível quando o serviço não está saudável. */
  detail: string;
}

/** Tempo máximo por verificação; evita que um serviço pendurado trave a tela. */
export const HEALTH_TIMEOUT_MS = 5_000;

function envValue(value: unknown): string {
  return typeof value === 'string' ? value.trim() : '';
}

/**
 * Lista de serviços verificada pela tela. As URLs são configuráveis por env
 * para permitir apontar o agente/ChirpStack em cada ambiente; o SaaS usa
 * `/health` (mesma origem, roteado pelo gateway/nginx).
 */
export function getHealthServices(): HealthServiceConfig[] {
  const env = import.meta.env;
  return [
    {
      id: 'saas',
      name: 'SaaS Backend',
      url: envValue(env.VITE_HEALTH_SAAS_URL) || '/health',
    },
    {
      id: 'agent',
      name: 'Client Agent',
      url: envValue(env.VITE_HEALTH_AGENT_URL),
    },
    {
      id: 'chirpstack',
      name: 'ChirpStack',
      url: envValue(env.VITE_HEALTH_CHIRPSTACK_URL),
    },
  ];
}

function unknownHealth(service: HealthServiceConfig): ServiceHealth {
  return {
    ...service,
    status: 'unknown',
    latencyMs: null,
    httpStatus: null,
    detail: service.url ? 'Aguardando verificação' : 'URL não configurada',
  };
}

export function initialHealthState(
  services: HealthServiceConfig[] = getHealthServices(),
): ServiceHealth[] {
  return services.map(unknownHealth);
}

interface HealthPayload {
  status?: unknown;
}

/**
 * Verifica um serviço e nunca lança: falha de rede/timeout vira `down`.
 *
 * A presença de resposta HTTP não basta para considerar "up": uma rota
 * `/health` não roteada cai no fallback do SPA (200 com `text/html`), por isso
 * o `content-type` é validado. `validateStatus` mantém 4xx/5xx como diagnóstico
 * (ex.: 503 com `status="degraded"`) em vez de exceção.
 */
export async function checkServiceHealth(
  service: HealthServiceConfig,
  signal?: AbortSignal,
): Promise<ServiceHealth> {
  if (!service.url) return unknownHealth(service);

  const startedAt = performance.now();
  try {
    const response = await axios.get(service.url, {
      timeout: HEALTH_TIMEOUT_MS,
      signal,
      validateStatus: () => true,
      headers: { Accept: 'application/json, text/plain;q=0.9, */*;q=0.8' },
    });
    const latencyMs = Math.round(performance.now() - startedAt);
    const contentType = String(
      (response.headers as Record<string, unknown> | undefined)?.[
        'content-type'
      ] ?? '',
    ).toLowerCase();
    const payload = response.data as HealthPayload | undefined;
    const degraded = payload?.status === 'degraded';
    const isSpaFallback = contentType.includes('text/html');
    const httpOk = response.status >= 200 && response.status < 400;
    const up = httpOk && !degraded && !isSpaFallback;

    let detail = '';
    if (isSpaFallback) {
      detail = 'Resposta HTML: rota /health não está publicada';
    } else if (degraded) {
      detail = 'Serviço degradado';
    } else if (!httpOk) {
      detail = `HTTP ${response.status}`;
    }

    return {
      ...service,
      status: up ? 'up' : 'down',
      latencyMs,
      httpStatus: response.status,
      detail,
    };
  } catch (error) {
    return {
      ...service,
      status: 'down',
      latencyMs: Math.round(performance.now() - startedAt),
      httpStatus: null,
      detail: getErrorMessage(error, 'Serviço inacessível'),
    };
  }
}

/** Verifica todos os serviços em paralelo, preservando a ordem da lista. */
export function checkAllServices(
  services: HealthServiceConfig[] = getHealthServices(),
  signal?: AbortSignal,
): Promise<ServiceHealth[]> {
  return Promise.all(
    services.map((service) => checkServiceHealth(service, signal)),
  );
}
