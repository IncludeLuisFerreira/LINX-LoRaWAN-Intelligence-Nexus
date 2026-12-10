import axios, { type AxiosError } from 'axios';
import axiosRetry from 'axios-retry';

// O access token vive apenas em memória (nunca em localStorage/sessionStorage),
// reduzindo a superfície de ataque de XSS. O refresh token fica em cookie
// httpOnly controlado pelo backend.
let accessToken: string | null = null;

/** Quantidade de retries após a tentativa inicial (delays 1s/2s/4s). */
export const API_RETRY_MAX_RETRIES = 3;
export const API_RETRY_DELAYS_MS = [1000, 2000, 4000] as const;

const defaultRetryDelay = (retryCount: number): number =>
  API_RETRY_DELAYS_MS[retryCount - 1] ??
  API_RETRY_DELAYS_MS[API_RETRY_DELAYS_MS.length - 1] ??
  1000;

/**
 * Opções passadas ao axios-retry (objeto mutável para testes ajustarem).
 */
export const apiRetryOptions: {
  retries: number;
  retryDelay: (retryCount: number) => number;
  retryCondition: (error: AxiosError) => boolean;
} = {
  retries: API_RETRY_MAX_RETRIES,
  retryDelay: defaultRetryDelay,
  retryCondition: (error: AxiosError) => {
    const status = error.response?.status;
    // Retry em 5xx (3 tentativas, backoff 1s/2s/4s). 4xx não sofre retry.
    return typeof status === 'number' && status >= 500;
  },
};

export function configureApiRetry(
  overrides: Partial<{ maxRetries: number; delaysMs: number[] }>,
): void {
  if (typeof overrides.maxRetries === 'number') {
    apiRetryOptions.retries = overrides.maxRetries;
  }
  if (overrides.delaysMs) {
    const delays = [...overrides.delaysMs];
    apiRetryOptions.retryDelay = (retryCount: number) =>
      delays[retryCount - 1] ?? delays[delays.length - 1] ?? 1000;
  }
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
}

export function getAccessToken(): string | null {
  return accessToken;
}

export function clearAccessToken() {
  accessToken = null;
}

export const api = axios.create({
  baseURL: import.meta.env.VITE_API_URL ?? '/api/v1',
  // Necessário para o navegador enviar/receber o cookie httpOnly de refresh
  // em requisições cross-origin (ex.: Vite em :5173 e API em :8000).
  withCredentials: true,
});

// Retry automático em falhas transitórias (5xx) com backoff 1s/2s/4s.
// 4xx não sofre retry.
axiosRetry(api, apiRetryOptions);

// Interceptor de Requisição: Injeta o token Bearer em memória no Header
api.interceptors.request.use((config) => {
  if (accessToken) {
    config.headers.Authorization = `Bearer ${accessToken}`;
  }
  return config;
});

// Interceptor de Resposta: trata 401 (sessão expirada/inválida).
api.interceptors.response.use(
  (response) => response,
  (error: AxiosError) => {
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
