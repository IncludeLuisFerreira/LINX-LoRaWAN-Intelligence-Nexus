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
  for (const listener of accessTokenListeners) listener();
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

/** Métodos idempotentes que podem ser retentados sem risco de duplicar efeito. */
const IDEMPOTENT_METHODS = new Set(['get', 'head', 'options']);

/** Quantidade de retries após a tentativa inicial (delays 1s e 2s). */
export const API_RETRY_MAX_RETRIES = 2;
export const API_RETRY_BASE_DELAY_MS = 1000;

/**
 * Política efetiva do retry. Testes podem zerar `maxRetries` para falhar
 * rápido sem esperar o backoff real; a aplicação usa os defaults acima.
 */
export const apiRetryConfig = {
  maxRetries: API_RETRY_MAX_RETRIES,
  baseDelayMs: API_RETRY_BASE_DELAY_MS,
};

export function configureApiRetry(
  overrides: Partial<typeof apiRetryConfig>,
): void {
  Object.assign(apiRetryConfig, overrides);
}

type RetryableRequestConfig = InternalAxiosRequestConfig & {
  __retryCount?: number;
};

function isRetryableError(error: AxiosError): boolean {
  const config = error.config as RetryableRequestConfig | undefined;
  if (!config) return false;

  const method = (config.method ?? 'get').toLowerCase();
  if (!IDEMPOTENT_METHODS.has(method)) return false;
  if ((config.__retryCount ?? 0) >= apiRetryConfig.maxRetries) return false;
  // Cancelamento explícito não é falha transitória.
  if (error.code === 'ERR_CANCELED') return false;

  // Sem resposta: erro de rede/timeout. 4xx não é retentado.
  if (!error.response) return true;
  return error.response.status >= 500 && error.response.status <= 599;
}

function wait(ms: number): Promise<void> {
  return new Promise((resolve) => setTimeout(resolve, ms));
}

async function retryWithBackoff(error: AxiosError) {
  const config = error.config as RetryableRequestConfig;
  const retryCount = config.__retryCount ?? 0;
  config.__retryCount = retryCount + 1;

  await wait(apiRetryConfig.baseDelayMs * 2 ** retryCount);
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

export function setAccessToken(token: string | null) {
  accessToken = token;
  notifyAccessTokenChange();
}

export function getAccessToken(): string | null {
  return accessToken;
}

export function clearAccessToken() {
  setAccessToken(null);
}

export const api = axios.create({
  baseURL: import.meta.env.VITE_API_URL ?? '/api/v1',
  // Necessário para o navegador enviar/receber o cookie httpOnly de refresh
  // em requisições cross-origin (ex.: Vite em :5173 e API em :8000).
  withCredentials: true,
});

// Interceptor de Requisição: Injeta o token Bearer em memória no Header
api.interceptors.request.use((config) => {
  if (accessToken) {
    config.headers.Authorization = `Bearer ${accessToken}`;
  }
  return config;
});

// Interceptor de Resposta: trata 401 e retenta falhas transitórias de métodos
// idempotentes com backoff exponencial (1s/2s).
api.interceptors.response.use(
  (response) => response,
  async (error: AxiosError) => {
    if (error.response?.status === 401) {
      const requestUrl = String(error.config?.url ?? '');
      const isLoginRequest = requestUrl.includes('/auth/login');

      // Credenciais inválidas no próprio login: não tratar como sessão expirada.
      if (!isLoginRequest) {
        clearAccessToken();

        if (unauthorizedHandler) {
          unauthorizedHandler();
        } else if (window.location.pathname !== '/login') {
          // Fallback sem provider/router (ex.: fora da árvore React).
          window.location.href = '/login';
        }
      }
    }

    if (isRetryableError(error)) {
      return retryWithBackoff(error);
    }

    return Promise.reject(error);
  },
);

export function getErrorMessage(
  error: unknown,
  fallbackMessage = 'Ocorreu um erro inesperado.',
): string {
  if (axios.isAxiosError(error)) {
    const data = error.response?.data as
      { detail?: unknown; message?: unknown } | undefined;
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
