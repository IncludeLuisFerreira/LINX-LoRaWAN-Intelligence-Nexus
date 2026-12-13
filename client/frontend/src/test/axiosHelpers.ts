import {
  AxiosError,
  type AxiosResponse,
  type InternalAxiosRequestConfig,
} from 'axios';

/**
 * Helpers compartilhados pelos testes de axios (`api.test.ts` e
 * `Topbar.test.tsx`) para montar respostas e erros sem duplicação.
 */
export function responseWith(
  config: InternalAxiosRequestConfig,
  status: number,
  data: unknown = {},
): AxiosResponse {
  return {
    data,
    status,
    statusText: String(status),
    headers: {},
    config,
  };
}

/**
 * Monta um `AxiosError`. Sem `status`, representa falha de rede/timeout (sem
 * `response`); com `status`, um erro HTTP com `response`.
 */
export function requestError(
  config: InternalAxiosRequestConfig,
  status?: number,
  code?: string,
): AxiosError {
  const resolvedCode = code ?? (status ? 'ERR_BAD_RESPONSE' : 'ERR_NETWORK');
  return new AxiosError(
    status ? `Request failed with status code ${status}` : 'Network Error',
    resolvedCode,
    config,
    undefined,
    status ? responseWith(config, status) : undefined,
  );
}
