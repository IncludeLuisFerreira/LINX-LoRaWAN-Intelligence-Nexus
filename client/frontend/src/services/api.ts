import axios, { type AxiosError, type InternalAxiosRequestConfig } from 'axios';

// O access token vive apenas em memória (nunca em localStorage/sessionStorage),
// reduzindo a superfície de ataque de XSS. O refresh token fica em cookie
// httpOnly controlado pelo backend.
//
// Este módulo é a fonte única de verdade do token: `setAccessToken` e
// `clearAccessToken` são as únicas mutações e notificam os assinantes. O
// AuthContext consome via `useSyncExternalStore`, evitando estado duplicado.
let accessToken: string | null = null;
const accessTokenListeners = new Set<() => void>();

function notifyAccessTokenChange(): void {
  // Snapshot + try/catch: um listener que falha ou se desinscreve durante a
  // notificação não impede os demais de receberem o novo token.
  for (const listener of [...accessTokenListeners]) {
    try {
      listener();
    } catch {
      // Erros de listener são isolados; o estado do módulo já foi atualizado.
    }
  }
}

/** Assina mudanças no access token. Retorna a função de cleanup. */
export function subscribeAccessToken(listener: () => void): () => void {
  accessTokenListeners.add(listener);
  return () => {
    accessTokenListeners.delete(listener);
  };
}

/** Snapshot atual para `useSyncExternalStore`. */
export function getAccessTokenSnapshot(): string | null {
  return accessToken;
}

/**
 * Conectividade observada pelo interceptor de resposta. Vive no módulo (fora
 * do React) para ser a fonte única de verdade entre o axios e o header; o
 * React assina via `useSyncExternalStore`.
 */
let backendOnline = true;
const backendOnlineListeners = new Set<() => void>();

function notifyBackendOnlineChange(): void {
  for (const listener of [...backendOnlineListeners]) {
    try {
      listener();
    } catch {
      // Erros de listener são isolados; o estado do módulo já foi atualizado.
    }
  }
}

/**
 * Atualiza a conectividade e notifica o header apenas em transições.
 *
 * @internal Mutação de estado de módulo; a aplicação só lê via
 * `useBackendOnline`. Exportada para testes e para o interceptor abaixo.
 */
export function setBackendOnline(next: boolean): void {
  if (backendOnline === next) return;
  backendOnline = next;
  notifyBackendOnlineChange();
}

/** Assina mudanças de conectividade. Retorna a função de cleanup. */
export function subscribeBackendOnline(listener: () => void): () => void {
  backendOnlineListeners.add(listener);
  return () => {
    backendOnlineListeners.delete(listener);
  };
}

/** Snapshot atual de conectividade para `useSyncExternalStore`. */
export function getBackendOnlineSnapshot(): boolean {
  return backendOnline;
}

/**
 * Geração da sessão. Incrementada em qualquer login/logout/expiração; um
 * refresh em voo só aplica o token se a geração capturada no início ainda for
 * a atual. Impede que um refresh lento "ressuscite" uma sessão já encerrada
 * (ou sobrescreva um login mais recente).
 */
let sessionGeneration = 0;

/** Métodos idempotentes que podem ser retentados sem risco de duplicar efeito. */
const IDEMPOTENT_METHODS = new Set(['get', 'head', 'options']);

/** Quantidade de retries após a tentativa inicial (delays 1s/2s/4s). */
export const API_RETRY_MAX_RETRIES = 3;
export const API_RETRY_BASE_DELAY_MS = 1000;
/** Variação do backoff: evita que todos os clientes retentem em lockstep. */
export const API_RETRY_JITTER_RATIO = 0.2;
/** Teto para não bloquear a UI atrás de um Retry-After muito longo. */
export const API_RETRY_MAX_DELAY_MS = 30_000;

/** Status transitórios retentáveis (allowlist; 501/505 ficam de fora). */
export const RETRYABLE_STATUS_CODES: ReadonlySet<number> = new Set([
  429, 500, 502, 503, 504,
]);

/**
 * Política efetiva do retry. Testes podem zerar `maxRetries` para falhar
 * rápido sem esperar o backoff real; a aplicação usa os defaults acima.
 */
export const apiRetryConfig = {
  maxRetries: API_RETRY_MAX_RETRIES,
  baseDelayMs: API_RETRY_BASE_DELAY_MS,
  jitterRatio: API_RETRY_JITTER_RATIO,
  maxDelayMs: API_RETRY_MAX_DELAY_MS,
};

export function configureApiRetry(
  overrides: Partial<typeof apiRetryConfig>,
): void {
  Object.assign(apiRetryConfig, overrides);
}

type RetryableRequestConfig = InternalAxiosRequestConfig & {
  __retryCount?: number;
  /** Impede novas tentativas de refresh após o primeiro reenvio autenticado. */
  _retry?: boolean;
};

/** Abort/cancelamento não é falha de sessão: pode ser login/logout/timeout. */
function isAbortError(error: unknown): boolean {
  if (!error || typeof error !== 'object') return false;
  const candidate = error as { code?: unknown; name?: unknown };
  return (
    candidate.code === 'ERR_CANCELED' ||
    candidate.name === 'CanceledError' ||
    candidate.name === 'AbortError'
  );
}

/**
 * Reflete no estado global de conectividade o resultado do interceptor.
 *
 * Receber qualquer resposta HTTP prova que o backend está acessível; só um
 * status 5xx (ou a ausência de resposta: rede/timeout) indica degradação. Um
 * 4xx, portanto, também restaura `online` — do contrário o badge ficaria preso
 * em "Offline" após uma recuperação em que a primeira chamada foi rejeitada por
 * validação/autorização. Cancelamento do cliente não é indisponibilidade.
 * Requisições em voo seguem seu fluxo normal — aqui só lemos o erro.
 */
function updateBackendConnectivityFromError(error: AxiosError): void {
  if (isAbortError(error)) return;
  if (error.response) {
    setBackendOnline(error.response.status < 500);
    return;
  }
  setBackendOnline(false);
}

/**
 * Lê `Retry-After` (segundos ou HTTP date) do erro. Retorna 0 quando ausente
 * ou inválido; o valor é usado como piso do backoff (respeita o servidor).
 */
export function retryAfterMs(error?: AxiosError): number {
  const headers = error?.response?.headers as
    Record<string, unknown> | undefined;
  const raw = headers?.['retry-after'] ?? headers?.['Retry-After'];
  if (typeof raw === 'number') return Math.max(0, raw * 1000);
  if (typeof raw !== 'string' || raw.trim() === '') return 0;

  const seconds = Number(raw);
  if (Number.isFinite(seconds)) return Math.max(0, seconds * 1000);
  const date = Date.parse(raw);
  return Number.isNaN(date) ? 0 : Math.max(0, date - Date.now());
}

/**
 * Backoff exponencial (1s/2s/4s) com jitter, respeitando `Retry-After` e o
 * teto de `maxDelayMs`. Exportado para os testes verificarem os valores reais
 * em vez de apenas avançar o relógio.
 */
export function computeRetryDelay(
  retryCount: number,
  error?: AxiosError,
): number {
  const exponential = apiRetryConfig.baseDelayMs * 2 ** retryCount;
  const jitter = apiRetryConfig.jitterRatio;
  const randomized = exponential * (1 - jitter + Math.random() * 2 * jitter);
  const delay = Math.max(randomized, retryAfterMs(error));
  return Math.min(delay, apiRetryConfig.maxDelayMs);
}

function isRetryableError(error: AxiosError): boolean {
  const config = error.config as RetryableRequestConfig | undefined;
  if (!config) return false;

  const method = (config.method ?? 'get').toLowerCase();
  if (!IDEMPOTENT_METHODS.has(method)) return false;
  if ((config.__retryCount ?? 0) >= apiRetryConfig.maxRetries) return false;
  // Cancelamento/abort explícito e timeout não são falhas transitórias.
  if (isAbortError(error) || error.code === 'ECONNABORTED') return false;

  // Sem resposta: falha de rede (timeout já foi excluído acima).
  if (!error.response) return true;

  const status = error.response.status;
  if (!RETRYABLE_STATUS_CODES.has(status)) return false;
  // 429 só é retentado quando o servidor pede explicitamente via Retry-After.
  if (status === 429) return retryAfterMs(error) > 0;
  return true;
}

function wait(ms: number): Promise<void> {
  return new Promise((resolve) => setTimeout(resolve, ms));
}

async function retryWithBackoff(error: AxiosError) {
  const config = error.config as RetryableRequestConfig;
  const retryCount = config.__retryCount ?? 0;
  config.__retryCount = retryCount + 1;

  await wait(computeRetryDelay(retryCount, error));
  return api.request(config);
}

type UnauthorizedHandler = () => void;
let unauthorizedHandler: UnauthorizedHandler | null = null;

/**
 * Registra o handler global de sessão expirada/inválida (401). O AuthProvider
 * deve registrar um callback que limpe o estado de auth e navegue para /login
 * via router; `null` remove o registro.
 */
export function setUnauthorizedHandler(handler: UnauthorizedHandler | null) {
  unauthorizedHandler = handler;
}

/**
 * Aplica um token de uma sessão existente (login/troca de token). Inicia uma
 * nova geração de sessão e invalida qualquer refresh antigo em voo.
 */
export function setAccessToken(token: string | null) {
  sessionGeneration += 1;
  refreshCooldownUntil = 0;
  invalidateRefresh();
  const changed = !Object.is(token, accessToken);
  accessToken = token;
  if (changed) notifyAccessTokenChange();
}

/**
 * Aplica o token renovado pelo refresh: pertence à mesma sessão, então NÃO
 * incrementa a geração nem invalida o refresh em voo (é ele próprio).
 */
function applyRefreshedToken(token: string): void {
  accessToken = token;
  refreshCooldownUntil = 0;
  notifyAccessTokenChange();
}

export function getAccessToken(): string | null {
  return accessToken;
}

/**
 * Introspecção somente-leitura do cooldown anti-storm de refresh. Existe para
 * diagnóstico e testes (ex.: garantir que `clearAccessToken` não o zera);
 * não faz parte do fluxo da aplicação e não altera comportamento.
 */
export function getRefreshCooldownUntil(): number {
  return refreshCooldownUntil;
}

export function clearAccessToken() {
  // Não delega a `setAccessToken(null)`: o logout não deve zerar o cooldown
  // anti-storm de refresh, apenas encerrar a sessão atual.
  sessionGeneration += 1;
  invalidateRefresh();
  accessToken = null;
  notifyAccessTokenChange();
}

export const api = axios.create({
  baseURL: import.meta.env.VITE_API_URL ?? '/api/v1',
  // Necessário para o navegador enviar/receber o cookie httpOnly de refresh
  // em requisições cross-origin (ex.: Vite em :5173 e API em :8000).
  withCredentials: true,
});

/** Rotas públicas de auth, relativas ao `baseURL` da API. */
export const PUBLIC_AUTH_PATHS: ReadonlySet<string> = new Set([
  '/auth/login',
  '/auth/logout',
  '/auth/refresh',
  '/auth/token',
  '/auth/cognito/exchange',
  '/auth/auth0/exchange',
]);

function normalizePathname(pathname: string): string {
  const trimmed = pathname.replace(/\/+$/, '');
  if (!trimmed) return '/';
  return trimmed.startsWith('/') ? trimmed : `/${trimmed}`;
}

function stripQueryAndHash(url: string): string {
  return url.split(/[?#]/, 1)[0] ?? '';
}

function isAbsoluteUrl(url: string): boolean {
  return /^[a-z][a-z\d+\-.]*:\/\//i.test(url) || url.startsWith('//');
}

/** Reproduz o `combineURLs` do axios: concatena base + URL relativa. */
function combineUrls(baseURL: string, url: string): string {
  return `${baseURL.replace(/\/+$/, '')}/${url.replace(/^\/+/, '')}`;
}

function toPathname(url: string): string {
  return normalizePathname(
    isAbsoluteUrl(url)
      ? new URL(url, 'http://localhost').pathname
      : stripQueryAndHash(url),
  );
}

/**
 * Resolve o pathname da requisição como o axios monta a URL final a partir de
 * `baseURL` + `url` (`combineURLs` para URLs relativas), removendo o prefixo do
 * `baseURL` para comparar com as rotas públicas. Uma URL absoluta mantém seu
 * próprio pathname/origin — o `baseURL` não é concatenado nela.
 */
function requestPathname(url: string | undefined): string {
  if (!url) return '/';

  const baseURL = String(api.defaults.baseURL ?? '/');
  const combined = isAbsoluteUrl(url) ? url : combineUrls(baseURL, url);
  const pathname = toPathname(combined);
  const basePathname = toPathname(baseURL);

  if (basePathname !== '/' && pathname.startsWith(`${basePathname}/`)) {
    return pathname.slice(basePathname.length) || '/';
  }
  return pathname;
}

export function isPublicAuthPath(url: string | undefined): boolean {
  return PUBLIC_AUTH_PATHS.has(requestPathname(url));
}

interface RefreshResponse {
  access_token: string;
}

export const REFRESH_TIMEOUT_MS = 10_000;
const REFRESH_COOLDOWN_MS = 5_000;

let refreshPromise: Promise<string> | null = null;
let refreshAbortController: AbortController | null = null;
/** Evita rajada de refresh quando o backend está degradado (falha não-401). */
let refreshCooldownUntil = 0;

/**
 * Invalida um refresh em voo (aborta a requisição e libera o single-flight).
 * Chamado em login/logout/expiração para que a resposta atrasada de um refresh
 * antigo não aplique um token de uma sessão já encerrada.
 */
export function invalidateRefresh(): void {
  refreshAbortController?.abort();
  refreshAbortController = null;
  refreshPromise = null;
}

/**
 * Renova o access token usando o cookie httpOnly. Chamadas concorrentes
 * compartilham a mesma Promise (single-flight). O backend não rotaciona o
 * refresh token; o cookie é reemitido com o mesmo TTL e o access token é novo.
 */
export function refreshAccessToken(): Promise<string> {
  if (refreshPromise) return refreshPromise;

  const generation = sessionGeneration;
  const controller = new AbortController();
  refreshAbortController = controller;

  const request = api
    .post<RefreshResponse>('/auth/refresh', undefined, {
      withCredentials: true,
      signal: controller.signal,
      // Anti-CSRF exigido pelo backend (#297): formulários HTML cross-site
      // não conseguem definir este header; um 403 encerra a sessão.
      headers: { 'X-Requested-With': 'XMLHttpRequest' },
    })
    .then(({ data }) => {
      if (generation !== sessionGeneration) {
        throw new Error('refresh invalidado por uma sessão mais nova');
      }
      // Token renovado pertence à mesma sessão: aplica sem incrementar a
      // geração nem invalidar o refresh.
      applyRefreshedToken(data.access_token);
      return data.access_token;
    });

  let timeoutId: ReturnType<typeof setTimeout> | undefined;
  const timeout = new Promise<never>((_, reject) => {
    timeoutId = setTimeout(() => {
      // Backend pendurado: o refresh não respondeu dentro do timeout. Sinaliza
      // offline antes do abort, pois o `ERR_CANCELED` resultante é ignorado
      // pelo interceptor (cancelamento não é tratado como indisponibilidade).
      setBackendOnline(false);
      controller.abort();
      reject(new Error('refresh expirou'));
    }, REFRESH_TIMEOUT_MS);
  });

  const promise: Promise<string> = Promise.race([request, timeout]).finally(
    () => {
      if (timeoutId !== undefined) clearTimeout(timeoutId);
      if (refreshAbortController === controller) {
        refreshAbortController = null;
      }
      if (refreshPromise === promise) {
        refreshPromise = null;
      }
    },
  );

  refreshPromise = promise;
  return promise;
}

/**
 * Encerra a sessão uma única vez. Sem token em memória não há estado a
 * limpar; o AuthGuard já cuida do redirect para /login.
 */
function handleSessionExpired(): void {
  if (!accessToken) return;

  clearAccessToken();

  if (unauthorizedHandler) {
    unauthorizedHandler();
  } else if (window.location.pathname !== '/login') {
    window.location.href = '/login';
  }
}

// Interceptor de Requisição: injeta o token Bearer em memória no Header. Rotas
// públicas de auth (login/refresh/logout/...) nunca carregam um token expirado.
api.interceptors.request.use((config) => {
  if (isPublicAuthPath(config.url)) {
    delete config.headers.Authorization;
  } else if (accessToken) {
    config.headers.Authorization = `Bearer ${accessToken}`;
  }
  return config;
});

// Interceptor de Resposta: renova a sessão em 401 (single-flight) e retenta
// falhas transitórias de métodos idempotentes com backoff 1s/2s/4s (com jitter).
// A ordem importa: 401 é tratado antes; o retry fica no final da cadeia para
// não reprocessar o refresh nem conflitar com `_retry`.
api.interceptors.response.use(
  (response) => {
    // Qualquer resposta bem-sucedida prova que o backend está acessível.
    setBackendOnline(true);
    return response;
  },
  async (error: AxiosError) => {
    if (error.response?.status === 401) {
      // 401 é uma resposta: o backend está acessível mesmo antes do refresh.
      updateBackendConnectivityFromError(error);

      const config = error.config as RetryableRequestConfig | undefined;

      if (!config) {
        handleSessionExpired();
        return Promise.reject(error);
      }

      const requestUrl = String(config.url ?? '');

      // Rotas públicas de auth não entram no fluxo de renovação.
      if (isPublicAuthPath(requestUrl)) {
        if (requestPathname(requestUrl) === '/auth/refresh') {
          // Refresh inválido = sessão morta; logout único, sem novo refresh.
          handleSessionExpired();
        }
        return Promise.reject(error);
      }

      // Sem token e sem renovação em andamento não há o que renovar.
      if (!accessToken && !refreshPromise) {
        return Promise.reject(error);
      }

      // O 401 pode ser de um token antigo: se o token atual já mudou (ex.:
      // refresh concluído enquanto a requisição estava em voo), basta retentar
      // com o token atual, sem disparar outra renovação.
      const sentAuthorization = String(config.headers?.Authorization ?? '');
      if (accessToken && sentAuthorization !== `Bearer ${accessToken}`) {
        config.headers.Authorization = `Bearer ${accessToken}`;
        return api.request(config);
      }

      if (config._retry) {
        // O token renovado também foi rejeitado: encerra sem loop.
        handleSessionExpired();
        return Promise.reject(error);
      }

      // Backend acabou de falhar a renovação por motivo transitório: não
      // insiste a cada requisição durante o cooldown.
      if (Date.now() < refreshCooldownUntil) {
        handleSessionExpired();
        return Promise.reject(error);
      }

      config._retry = true;
      const refreshGeneration = sessionGeneration;
      try {
        const token = await refreshAccessToken();
        config.headers.Authorization = `Bearer ${token}`;
        return api.request(config);
      } catch (refreshError) {
        // Login/logout invalidou o refresh em voo: a geração mudou (o abort é
        // consequência, não sintoma de sessão morta). Nunca derrubar a sessão
        // nova por causa da resposta atrasada da sessão antiga.
        if (
          refreshGeneration !== sessionGeneration ||
          isAbortError(refreshError)
        ) {
          return Promise.reject(refreshError);
        }

        const status = (refreshError as AxiosError).response?.status;
        if (status !== 401) {
          // Falha de rede/timeout/5xx na mesma sessão: não deixa
          // `isAuthenticated=true` com um token sem validade conhecida e evita
          // storm de refreshes.
          refreshCooldownUntil = Date.now() + REFRESH_COOLDOWN_MS;
          handleSessionExpired();
        }
        return Promise.reject(refreshError);
      }
    }

    // Só decide a conectividade depois de saber se haverá retry: um 5xx
    // transitório pode se recuperar no backoff (1s/2s/4s) e não deve piscar o
    // badge. O sucesso do retry restaura `online` pelo handler acima.
    if (isRetryableError(error)) {
      return retryWithBackoff(error);
    }

    updateBackendConnectivityFromError(error);
    return Promise.reject(error);
  },
);

export function getErrorMessage(
  error: unknown,
  fallbackMessage = 'Ocorreu um erro inesperado.',
): string {
  if (axios.isAxiosError(error)) {
    const data = error.response?.data as
      | {
          detail?: unknown;
          message?: unknown;
          code?: unknown;
          feature?: unknown;
          modality?: unknown;
        }
      | undefined;
    if (data?.code === 'feature_disabled') {
      const feature =
        typeof data.feature === 'string' ? data.feature : 'recurso';
      const modality =
        typeof data.modality === 'string' ? data.modality : 'atual';
      return `Recurso "${feature}" indisponível no modo ${modality}.`;
    }
    if (typeof data?.detail === 'string' && data.detail) return data.detail;
    if (Array.isArray(data?.detail)) {
      const messages = data.detail
        .map((item) =>
          item && typeof item === 'object' && 'msg' in item
            ? String((item as { msg: unknown }).msg)
            : '',
        )
        .filter(Boolean);
      if (messages.length > 0) return messages.join('; ');
    }
    if (typeof data?.message === 'string' && data.message) return data.message;
    return error.message || fallbackMessage;
  }
  if (error instanceof Error) {
    return error.message;
  }
  return fallbackMessage;
}
