import {
  AxiosError,
  type AxiosResponse,
  type InternalAxiosRequestConfig,
} from 'axios';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { requestError, responseWith } from '../test/axiosHelpers';
import {
  api,
  API_RETRY_BASE_DELAY_MS,
  API_RETRY_MAX_RETRIES,
  clearAccessToken,
  computeRetryDelay,
  configureApiRetry,
  getAccessToken,
  getAccessTokenSnapshot,
  getBackendOnlineSnapshot,
  getErrorMessage,
  getRefreshCooldownUntil,
  isPublicAuthPath,
  REFRESH_TIMEOUT_MS,
  refreshAccessToken,
  retryAfterMs,
  RETRYABLE_STATUS_CODES,
  setAccessToken,
  setBackendOnline,
  setUnauthorizedHandler,
  subscribeAccessToken,
  subscribeBackendOnline,
} from './api';

// O token e o cooldown anti-storm vivem no módulo api.ts; sem este reset
// vazariam entre os casos. `setAccessToken(null)` também zera
// `refreshCooldownUntil`, então o estado de um teste não muda a ordem dos
// demais (ex.: testes de cooldown dependiam de `clearAccessToken` antes).
afterEach(() => {
  setAccessToken(null);
  setBackendOnline(true);
});

function axiosErrorWithData(
  data: unknown,
  message = 'Request failed with status code 404',
) {
  return Object.assign(new Error(message), {
    isAxiosError: true,
    response: { data },
  });
}

describe('getErrorMessage', () => {
  it('returns the FastAPI detail field from an axios error response', () => {
    const error = axiosErrorWithData({ detail: 'Tenant not found!' });

    expect(getErrorMessage(error)).toBe('Tenant not found!');
  });

  it('falls back to the generic message when the response has no detail', () => {
    const error = axiosErrorWithData({}, 'Request failed with status code 500');

    expect(getErrorMessage(error)).toBe('Request failed with status code 500');
  });

  it('prefers detail over message when both are present', () => {
    const error = axiosErrorWithData(
      { detail: 'Application not found!', message: 'generic' },
      'Request failed with status code 404',
    );

    expect(getErrorMessage(error)).toBe('Application not found!');
  });

  it('supports legacy message field for backward compatibility', () => {
    const error = axiosErrorWithData({ message: 'legacy error' });

    expect(getErrorMessage(error)).toBe('legacy error');
  });

  it('returns the message of a plain Error', () => {
    expect(getErrorMessage(new Error('boom'))).toBe('boom');
  });

  it('joins FastAPI 422 detail array messages', () => {
    const error = axiosErrorWithData({
      detail: [
        { msg: 'description must not be empty', loc: ['body', 'description'] },
        { msg: 'name too short', loc: ['body', 'name'] },
      ],
    });

    expect(getErrorMessage(error)).toBe(
      'description must not be empty; name too short',
    );
  });

  it('maps feature_disabled responses to a readable message', () => {
    const error = axiosErrorWithData({
      code: 'feature_disabled',
      feature: 'dashboard',
      modality: 'infra',
    });

    expect(getErrorMessage(error)).toBe(
      'Recurso "dashboard" indisponível no modo infra.',
    );
  });

  it('returns the fallback for unknown values', () => {
    expect(getErrorMessage('nope')).toBe('Ocorreu um erro inesperado.');

    expect(getErrorMessage(null, 'custom')).toBe('custom');
  });
});

describe('api auth configuration', () => {
  it('keeps the access token only in memory', () => {
    setAccessToken('memory-jwt');
    expect(getAccessToken()).toBe('memory-jwt');

    clearAccessToken();
    expect(getAccessToken()).toBeNull();
  });

  it('sends credentials so the httpOnly refresh cookie is stored', () => {
    expect(api.defaults.withCredentials).toBe(true);
  });
});

describe('api connectivity interceptor', () => {
  beforeEach(() => {
    // Sem retry: o erro chega direto ao interceptor e o estado é observável.
    configureApiRetry({ maxRetries: 0 });
    setBackendOnline(true);
  });

  it('marks the backend offline on 5xx', async () => {
    const adapter = vi.fn(async (config: InternalAxiosRequestConfig) => {
      throw requestError(config, 503);
    });

    await expect(api.get('/offline-503', { adapter })).rejects.toMatchObject({
      response: { status: 503 },
    });

    expect(getBackendOnlineSnapshot()).toBe(false);
  });

  it('marks the backend offline on a network error without response', async () => {
    const adapter = vi.fn(async (config: InternalAxiosRequestConfig) => {
      throw requestError(config);
    });

    await expect(
      api.get('/offline-network', { adapter }),
    ).rejects.toMatchObject({ code: 'ERR_NETWORK' });

    expect(getBackendOnlineSnapshot()).toBe(false);
  });

  it('marks the backend offline on a timeout', async () => {
    const adapter = vi.fn(async (config: InternalAxiosRequestConfig) => {
      throw new AxiosError('timeout', 'ECONNABORTED', config);
    });

    await expect(
      api.get('/offline-timeout', { adapter }),
    ).rejects.toMatchObject({ code: 'ECONNABORTED' });

    expect(getBackendOnlineSnapshot()).toBe(false);
  });

  it('marks the backend online on a successful response', async () => {
    setBackendOnline(false);
    const adapter = vi.fn(async (config: InternalAxiosRequestConfig) =>
      responseWith(config, 200, { ok: true }),
    );

    const response = await api.get('/online', { adapter });

    expect(response.data).toEqual({ ok: true });
    expect(getBackendOnlineSnapshot()).toBe(true);
  });

  it('recovers to online after a successful request following a failure', async () => {
    const failing = vi.fn(async (config: InternalAxiosRequestConfig) => {
      throw requestError(config, 500);
    });
    const recovering = vi.fn(async (config: InternalAxiosRequestConfig) =>
      responseWith(config, 200, { ok: true }),
    );

    await expect(api.get('/fails', { adapter: failing })).rejects.toMatchObject(
      {
        response: { status: 500 },
      },
    );
    expect(getBackendOnlineSnapshot()).toBe(false);

    await api.get('/recovers', { adapter: recovering });
    expect(getBackendOnlineSnapshot()).toBe(true);
  });

  it('does not mark offline on 4xx responses', async () => {
    const adapter = vi.fn(async (config: InternalAxiosRequestConfig) => {
      throw requestError(config, 404);
    });

    await expect(api.get('/not-found', { adapter })).rejects.toMatchObject({
      response: { status: 404 },
    });

    expect(getBackendOnlineSnapshot()).toBe(true);
  });

  it('restores online on a 4xx response after a previous failure', async () => {
    // Blip de rede marca offline; a próxima chamada volta 422 de validação.
    // Como o backend respondeu, ele está acessível e o badge deve sumir.
    setBackendOnline(false);
    const adapter = vi.fn(async (config: InternalAxiosRequestConfig) => {
      throw requestError(config, 422);
    });

    await expect(api.get('/invalid', { adapter })).rejects.toMatchObject({
      response: { status: 422 },
    });

    expect(getBackendOnlineSnapshot()).toBe(true);
  });

  it('does not flash offline for a 5xx that succeeds on retry', async () => {
    configureApiRetry({ maxRetries: 1, baseDelayMs: 0, jitterRatio: 0 });
    const listener = vi.fn();
    const unsubscribe = subscribeBackendOnline(listener);

    let calls = 0;
    const adapter = vi.fn(async (config: InternalAxiosRequestConfig) => {
      calls += 1;
      if (calls === 1) throw requestError(config, 503);
      return responseWith(config, 200, { ok: true });
    });

    await expect(api.get('/flaky', { adapter })).resolves.toMatchObject({
      data: { ok: true },
    });

    unsubscribe();
    expect(listener).not.toHaveBeenCalled();
    expect(getBackendOnlineSnapshot()).toBe(true);
  });

  it('does not mark offline when the client cancels the request', async () => {
    const adapter = vi.fn(async (config: InternalAxiosRequestConfig) => {
      throw new AxiosError(
        'canceled',
        'ERR_CANCELED',
        config,
        undefined,
        undefined,
      );
    });

    await expect(api.get('/canceled', { adapter })).rejects.toMatchObject({
      code: 'ERR_CANCELED',
    });

    expect(getBackendOnlineSnapshot()).toBe(true);
  });

  it('keeps in-flight requests intact when another request fails', async () => {
    let resolveSlow!: (value: AxiosResponse) => void;
    let slowConfig!: InternalAxiosRequestConfig;
    const slow = new Promise<AxiosResponse>((resolve) => {
      resolveSlow = resolve;
    });
    const slowAdapter = vi.fn((config: InternalAxiosRequestConfig) => {
      slowConfig = config;
      return slow;
    });

    const slowRequest = api.get('/slow', { adapter: slowAdapter });

    const failingAdapter = vi.fn(async (config: InternalAxiosRequestConfig) => {
      throw requestError(config, 502);
    });
    await expect(
      api.get('/fails', { adapter: failingAdapter }),
    ).rejects.toMatchObject({ response: { status: 502 } });
    expect(getBackendOnlineSnapshot()).toBe(false);

    // A falha de uma requisição não cancela nem altera a outra em voo.
    resolveSlow(responseWith(slowConfig, 200, { ok: true }));
    await expect(slowRequest).resolves.toMatchObject({ data: { ok: true } });
    expect(getBackendOnlineSnapshot()).toBe(true);
  });

  it('notifies subscribers only on connectivity transitions', () => {
    setBackendOnline(true);
    const listener = vi.fn();
    const unsubscribe = subscribeBackendOnline(listener);

    setBackendOnline(false);
    setBackendOnline(false);
    setBackendOnline(true);
    unsubscribe();
    setBackendOnline(false);

    expect(listener).toHaveBeenCalledTimes(2);
  });
});

describe('api retry policy', () => {
  afterEach(() => {
    configureApiRetry({
      maxRetries: API_RETRY_MAX_RETRIES,
      baseDelayMs: API_RETRY_BASE_DELAY_MS,
      jitterRatio: 0.2,
      maxDelayMs: 30_000,
    });
    vi.restoreAllMocks();
  });

  it('uses 1s/2s/4s exponential backoff', () => {
    configureApiRetry({ baseDelayMs: 1000, jitterRatio: 0 });

    expect([0, 1, 2, 3].map((count) => computeRetryDelay(count))).toEqual([
      1000, 2000, 4000, 8000,
    ]);
  });

  it('applies jitter around the nominal delay', () => {
    configureApiRetry({ baseDelayMs: 1000, jitterRatio: 0.2 });

    const random = vi.spyOn(Math, 'random');
    random.mockReturnValueOnce(0);
    expect(computeRetryDelay(0)).toBe(800);
    random.mockReturnValueOnce(0.999);
    expect(computeRetryDelay(0)).toBeCloseTo(1200, 0);
  });

  it('honors Retry-After as the delay floor', () => {
    configureApiRetry({ baseDelayMs: 1000, jitterRatio: 0 });
    const error = requestError(
      { method: 'get', headers: {} } as InternalAxiosRequestConfig,
      503,
    );
    error.response!.headers = { 'retry-after': '5' };

    expect(retryAfterMs(error)).toBe(5000);
    expect(computeRetryDelay(0, error)).toBe(5000);
  });

  it('caps very long delays', () => {
    configureApiRetry({ baseDelayMs: 1000, jitterRatio: 0, maxDelayMs: 30000 });

    expect(computeRetryDelay(10)).toBe(30000);
  });

  it('parses Retry-After seconds, HTTP dates and invalid values', () => {
    vi.useFakeTimers();
    vi.setSystemTime(new Date('2026-12-12T00:00:00.000Z'));
    try {
      const withHeader = (value: string) => {
        const error = requestError(
          { method: 'get', headers: {} } as InternalAxiosRequestConfig,
          503,
        );
        error.response!.headers = { 'retry-after': value };
        return retryAfterMs(error);
      };

      expect(withHeader('2')).toBe(2000);
      expect(withHeader('Sat, 12 Dec 2026 00:00:05 GMT')).toBe(5000);
      expect(withHeader('not-a-date')).toBe(0);
    } finally {
      vi.useRealTimers();
    }
  });

  it('keeps an allowlist of transient statuses', () => {
    expect([...RETRYABLE_STATUS_CODES].sort((a, b) => a - b)).toEqual([
      429, 500, 502, 503, 504,
    ]);
  });
});

describe('api retry interceptor', () => {
  beforeEach(() => {
    configureApiRetry({
      maxRetries: 3,
      baseDelayMs: 1000,
      jitterRatio: 0,
      maxDelayMs: 30_000,
    });
    vi.useFakeTimers();
  });

  afterEach(() => {
    configureApiRetry({ maxRetries: 0 });
    vi.useRealTimers();
    setUnauthorizedHandler(null);
  });

  it('retries an idempotent GET on 5xx with 3 retries and 1s/2s/4s', async () => {
    let calls = 0;
    const adapter = vi.fn(async (config: InternalAxiosRequestConfig) => {
      calls += 1;
      if (calls < 4) throw requestError(config, 503);
      return responseWith(config, 200, { ok: true });
    });

    const request = api.get('/retry-5xx', { adapter });
    await vi.advanceTimersByTimeAsync(0);
    await vi.advanceTimersByTimeAsync(1000);
    await vi.advanceTimersByTimeAsync(2000);
    await vi.advanceTimersByTimeAsync(4000);
    const response = await request;

    expect(response.data).toEqual({ ok: true });
    expect(adapter).toHaveBeenCalledTimes(4); // 1 tentativa inicial + 3 retries
  });

  it('gives up after 3 retries (4 tentativas no total)', async () => {
    const adapter = vi.fn(async (config: InternalAxiosRequestConfig) => {
      throw requestError(config, 502);
    });

    const request = api.get('/retry-exhausted', { adapter });
    const assertion = expect(request).rejects.toMatchObject({
      response: { status: 502 },
    });

    await vi.advanceTimersByTimeAsync(0);
    await vi.advanceTimersByTimeAsync(1000);
    await vi.advanceTimersByTimeAsync(2000);
    await vi.advanceTimersByTimeAsync(4000);
    await assertion;

    expect(adapter).toHaveBeenCalledTimes(4);
  });

  it.each([500, 504])('retries transient status %i', async (status) => {
    let calls = 0;
    const adapter = vi.fn(async (config: InternalAxiosRequestConfig) => {
      calls += 1;
      if (calls === 1) throw requestError(config, status);
      return responseWith(config, 200, { ok: true });
    });

    const request = api.get(`/retry-${status}`, { adapter });
    await vi.advanceTimersByTimeAsync(0);
    await vi.advanceTimersByTimeAsync(1000);
    await request;

    expect(adapter).toHaveBeenCalledTimes(2);
  });

  it('does not retry non-transient 501', async () => {
    const adapter = vi.fn(async (config: InternalAxiosRequestConfig) => {
      throw requestError(config, 501);
    });

    await expect(api.get('/retry-501', { adapter })).rejects.toMatchObject({
      response: { status: 501 },
    });

    expect(adapter).toHaveBeenCalledTimes(1);
  });

  it('retries 429 only when the server sends Retry-After', async () => {
    let calls = 0;
    const adapter = vi.fn(async (config: InternalAxiosRequestConfig) => {
      calls += 1;
      if (calls === 1) {
        const error = requestError(config, 429);
        error.response!.headers = { 'retry-after': '2' };
        throw error;
      }
      return responseWith(config, 200, { ok: true });
    });

    const request = api.get('/retry-429', { adapter });
    await vi.advanceTimersByTimeAsync(0);
    await vi.advanceTimersByTimeAsync(2000);
    await request;

    expect(adapter).toHaveBeenCalledTimes(2);
  });

  it('does not retry 429 without Retry-After', async () => {
    const adapter = vi.fn(async (config: InternalAxiosRequestConfig) => {
      throw requestError(config, 429);
    });

    await expect(api.get('/retry-429-bare', { adapter })).rejects.toMatchObject(
      {
        response: { status: 429 },
      },
    );

    expect(adapter).toHaveBeenCalledTimes(1);
  });

  it.each(['post', 'patch', 'delete'] as const)(
    'does not retry non-idempotent %s on 5xx',
    async (method) => {
      const adapter = vi.fn(async (config: InternalAxiosRequestConfig) => {
        throw requestError(config, 503);
      });

      await expect(
        api.request({ url: `/retry-${method}`, method, adapter }),
      ).rejects.toMatchObject({ response: { status: 503 } });

      expect(adapter).toHaveBeenCalledTimes(1);
    },
  );

  it('does not retry 4xx errors', async () => {
    const adapter = vi.fn(async (config: InternalAxiosRequestConfig) => {
      throw requestError(config, 404);
    });

    await expect(api.get('/retry-404', { adapter })).rejects.toMatchObject({
      response: { status: 404 },
    });

    expect(adapter).toHaveBeenCalledTimes(1);
  });

  it('retries network errors without a response', async () => {
    let calls = 0;
    const adapter = vi.fn(async (config: InternalAxiosRequestConfig) => {
      calls += 1;
      if (calls === 1) throw requestError(config);
      return responseWith(config, 200, { ok: true });
    });

    const request = api.get('/retry-network', { adapter });
    await vi.advanceTimersByTimeAsync(0);
    await vi.advanceTimersByTimeAsync(1000);
    const response = await request;

    expect(response.status).toBe(200);
    expect(adapter).toHaveBeenCalledTimes(2);
  });

  it('does not retry timeouts (ECONNABORTED)', async () => {
    const adapter = vi.fn(async (config: InternalAxiosRequestConfig) => {
      throw new AxiosError('timeout', 'ECONNABORTED', config);
    });

    await expect(api.get('/retry-timeout', { adapter })).rejects.toMatchObject({
      code: 'ECONNABORTED',
    });

    expect(adapter).toHaveBeenCalledTimes(1);
  });

  it('does not retry canceled requests', async () => {
    const adapter = vi.fn(async (config: InternalAxiosRequestConfig) => {
      throw new AxiosError(
        'canceled',
        'ERR_CANCELED',
        config,
        undefined,
        undefined,
      );
    });

    await expect(api.get('/retry-cancel', { adapter })).rejects.toMatchObject({
      code: 'ERR_CANCELED',
    });

    expect(adapter).toHaveBeenCalledTimes(1);
  });

  it('keeps the 401 refresh flow working with retries enabled', async () => {
    const originalAdapter = api.defaults.adapter;
    setAccessToken('expired-token');
    let resourceCalls = 0;
    const refresh = vi.fn();
    const adapter = vi.fn(async (config: InternalAxiosRequestConfig) => {
      if (config.url === '/auth/refresh') {
        refresh();
        return responseWith(config, 200, { access_token: 'fresh-token' });
      }
      resourceCalls += 1;
      if (config.headers.Authorization !== 'Bearer fresh-token') {
        throw requestError(config, 401);
      }
      if (resourceCalls === 2) throw requestError(config, 503);
      return responseWith(config, 200, { ok: true });
    });
    api.defaults.adapter = adapter as typeof api.defaults.adapter;

    try {
      const request = api.get('/resource-auth');
      await vi.advanceTimersByTimeAsync(0);
      await vi.advanceTimersByTimeAsync(1000);
      const response = await request;

      expect(response.data).toEqual({ ok: true });
      expect(refresh).toHaveBeenCalledTimes(1);
      expect(resourceCalls).toBe(3);
    } finally {
      api.defaults.adapter = originalAdapter;
      clearAccessToken();
    }
  });
});

describe('api access token store', () => {
  afterEach(() => {
    clearAccessToken();
    setUnauthorizedHandler(null);
    vi.unstubAllGlobals();
  });

  it('notifica os assinantes em set/clear e o unsubscribe interrompe', () => {
    const listener = vi.fn();
    const unsubscribe = subscribeAccessToken(listener);

    setAccessToken('memory-jwt');
    expect(listener).toHaveBeenCalledTimes(1);
    expect(getAccessTokenSnapshot()).toBe('memory-jwt');

    clearAccessToken();
    expect(listener).toHaveBeenCalledTimes(2);
    expect(getAccessTokenSnapshot()).toBeNull();

    unsubscribe();
    setAccessToken('outro-jwt');
    expect(listener).toHaveBeenCalledTimes(2);
  });

  it('zera o token e notifica assinantes em 401', async () => {
    vi.stubGlobal('window', {
      location: { pathname: '/login', href: '/login' },
    });
    const listener = vi.fn();
    const unsubscribe = subscribeAccessToken(listener);
    setAccessToken('jwt');
    listener.mockClear();

    const originalAdapter = api.defaults.adapter;
    // O interceptor da #381 tenta `/auth/refresh` antes de expirar; o adapter
    // precisa responder 401 também nessa rota.
    api.defaults.adapter = (async (config) => {
      throw requestError(config, 401);
    }) as typeof api.defaults.adapter;

    try {
      await expect(api.get('/secured')).rejects.toMatchObject({
        response: { status: 401 },
      });
    } finally {
      api.defaults.adapter = originalAdapter;
    }

    expect(getAccessToken()).toBeNull();
    expect(listener).toHaveBeenCalledTimes(1);
    unsubscribe();
  });

  it('não deixa token residual em 401 com unauthorizedHandler nulo', async () => {
    vi.stubGlobal('window', { location: { pathname: '/app', href: '/app' } });
    setUnauthorizedHandler(null);
    setAccessToken('residual-jwt');

    const originalAdapter = api.defaults.adapter;
    api.defaults.adapter = (async (config) => {
      throw requestError(config, 401);
    }) as typeof api.defaults.adapter;

    try {
      await expect(api.get('/secured')).rejects.toMatchObject({
        response: { status: 401 },
      });
    } finally {
      api.defaults.adapter = originalAdapter;
    }

    expect(getAccessToken()).toBeNull();
    expect(getAccessTokenSnapshot()).toBeNull();
  });

  it('mantém um listener ao remover outro', () => {
    const first = vi.fn();
    const second = vi.fn();
    const unsubscribeFirst = subscribeAccessToken(first);
    const unsubscribeSecond = subscribeAccessToken(second);

    setAccessToken('jwt-1');
    expect(first).toHaveBeenCalledTimes(1);
    expect(second).toHaveBeenCalledTimes(1);

    unsubscribeFirst();
    setAccessToken('jwt-2');
    expect(first).toHaveBeenCalledTimes(1);
    expect(second).toHaveBeenCalledTimes(2);

    unsubscribeSecond();
  });

  it('refresh bem-sucedido atualiza o token e notifica sem invalidar a sessão', async () => {
    const listener = vi.fn();
    const unsubscribe = subscribeAccessToken(listener);
    setAccessToken('expired-token');
    listener.mockClear();

    const originalAdapter = api.defaults.adapter;
    api.defaults.adapter = (async (config) =>
      responseWith(config, 200, {
        access_token: 'refreshed-token',
      })) as typeof api.defaults.adapter;

    try {
      const token = await refreshAccessToken();

      expect(token).toBe('refreshed-token');
      expect(getAccessToken()).toBe('refreshed-token');
      expect(listener).toHaveBeenCalledTimes(1);
      // A geração não avançou: um novo refresh continua funcionando.
      await expect(refreshAccessToken()).resolves.toBe('refreshed-token');
    } finally {
      api.defaults.adapter = originalAdapter;
      unsubscribe();
    }
  });
});

describe('isPublicAuthPath', () => {
  it('recognizes public auth routes by exact pathname', () => {
    expect(isPublicAuthPath('/auth/login')).toBe(true);
    expect(isPublicAuthPath('/auth/logout')).toBe(true);
    expect(isPublicAuthPath('/auth/refresh?x=1')).toBe(true);
    expect(isPublicAuthPath('/auth/cognito/exchange')).toBe(true);
    expect(isPublicAuthPath('/auth/auth0/exchange')).toBe(true);
    expect(isPublicAuthPath('/auth/login/')).toBe(true);
  });

  it('does not match auth substrings or query values', () => {
    expect(isPublicAuthPath('/users/auth/login-history')).toBe(false);
    expect(isPublicAuthPath('/tenants?next=/auth/login')).toBe(false);
    expect(isPublicAuthPath('/auth/login-history')).toBe(false);
    expect(isPublicAuthPath(undefined)).toBe(false);
  });

  it('combines relative URLs with the baseURL like axios', () => {
    const originalBaseURL = api.defaults.baseURL;
    try {
      api.defaults.baseURL = '/api/v1';

      // `combineURLs` duplica o prefixo quando ele já vem no `url` relativo.
      expect(isPublicAuthPath('/auth/login')).toBe(true);
      expect(isPublicAuthPath('/api/v1/auth/cognito/exchange')).toBe(false);
    } finally {
      api.defaults.baseURL = originalBaseURL;
    }
  });

  it('matches public routes when the API baseURL is absolute', () => {
    const originalBaseURL = api.defaults.baseURL;
    try {
      api.defaults.baseURL = 'https://api.example.com/api/v1/';

      expect(isPublicAuthPath('/auth/login')).toBe(true);
      expect(
        isPublicAuthPath('https://api.example.com/api/v1/auth/refresh'),
      ).toBe(true);
      expect(
        isPublicAuthPath(
          'https://api.example.com/api/v1/users/auth/login-history',
        ),
      ).toBe(false);
    } finally {
      api.defaults.baseURL = originalBaseURL;
    }
  });
});

describe('api 401 refresh', () => {
  const originalAdapter = api.defaults.adapter;
  const unauthorized = vi.fn();

  function installAdapter(
    handler: (config: InternalAxiosRequestConfig) => Promise<AxiosResponse>,
  ) {
    api.defaults.adapter = handler as typeof api.defaults.adapter;
  }

  beforeEach(() => {
    configureApiRetry({ maxRetries: 0 });
    setUnauthorizedHandler(unauthorized);
    setAccessToken('expired-token');
  });

  afterEach(() => {
    api.defaults.adapter = originalAdapter;
    setUnauthorizedHandler(null);
    clearAccessToken();
    unauthorized.mockReset();
  });

  it('sends the anti-CSRF header on the refresh request', async () => {
    let refreshHeaders: Record<string, unknown> | undefined;
    installAdapter(async (config) => {
      if (config.url === '/auth/refresh') {
        refreshHeaders = config.headers as Record<string, unknown>;
        return responseWith(config, 200, { access_token: 'fresh-token' });
      }
      throw requestError(config, 404);
    });

    await refreshAccessToken();

    expect(refreshHeaders?.['X-Requested-With']).toBe('XMLHttpRequest');
  });

  it('refreshes once and retries all concurrent requests', async () => {
    const refreshCalls = vi.fn();
    installAdapter(async (config) => {
      if (config.url === '/auth/refresh') {
        refreshCalls();
        return responseWith(config, 200, { access_token: 'fresh-token' });
      }
      if (config.headers.Authorization === 'Bearer fresh-token') {
        return responseWith(config, 200, { url: config.url });
      }
      throw requestError(config, 401);
    });

    const responses = await Promise.all(
      Array.from({ length: 5 }, (_, index) => api.get(`/resource-${index}`)),
    );

    expect(refreshCalls).toHaveBeenCalledTimes(1);
    expect(responses.map((response) => response.data.url)).toEqual([
      '/resource-0',
      '/resource-1',
      '/resource-2',
      '/resource-3',
      '/resource-4',
    ]);
    expect(getAccessToken()).toBe('fresh-token');
  });

  it('logs out once and rejects the queue when refresh returns 401', async () => {
    const refreshCalls = vi.fn();
    installAdapter(async (config) => {
      if (config.url === '/auth/refresh') {
        refreshCalls();
      }
      throw requestError(config, 401);
    });

    const results = await Promise.allSettled(
      Array.from({ length: 5 }, (_, index) => api.get(`/expired-${index}`)),
    );

    expect(refreshCalls).toHaveBeenCalledTimes(1);
    expect(unauthorized).toHaveBeenCalledTimes(1);
    expect(getAccessToken()).toBeNull();
    expect(results.every((result) => result.status === 'rejected')).toBe(true);
  });

  it('preserva o cooldown anti-storm de refresh em clearAccessToken', async () => {
    installAdapter(async (config) => {
      if (config.url === '/auth/refresh') {
        // Falha de rede (sem response): não é 401, então o interceptor marca
        // cooldown antes de encerrar a sessão.
        throw requestError(config);
      }
      throw requestError(config, 401);
    });

    await expect(api.get('/protected')).rejects.toBeTruthy();

    expect(unauthorized).toHaveBeenCalledTimes(1);
    expect(getAccessToken()).toBeNull();

    const cooldown = getRefreshCooldownUntil();
    expect(cooldown).toBeGreaterThan(Date.now());

    // Regressão: quando clearAccessToken delegava a setAccessToken(null), o
    // cooldown era zerado e o backend degradado levava uma nova rajada de
    // refresh.
    clearAccessToken();

    expect(getRefreshCooldownUntil()).toBe(cooldown);
  });

  it('does not refresh without an in-memory token', async () => {
    clearAccessToken();
    const refreshCalls = vi.fn();
    installAdapter(async (config) => {
      if (config.url === '/auth/refresh') {
        refreshCalls();
      }
      throw requestError(config, 401);
    });

    await expect(api.get('/no-session')).rejects.toMatchObject({
      response: { status: 401 },
    });

    expect(refreshCalls).not.toHaveBeenCalled();
    expect(unauthorized).not.toHaveBeenCalled();
  });

  it('refresh 401 without a token does not trigger logout', async () => {
    clearAccessToken();
    installAdapter(async (config) => {
      throw requestError(config, 401);
    });

    await expect(refreshAccessToken()).rejects.toMatchObject({
      response: { status: 401 },
    });

    expect(unauthorized).not.toHaveBeenCalled();
  });

  it('ends the session without looping when the retry also gets 401', async () => {
    const refreshCalls = vi.fn();
    const resourceCalls = vi.fn();
    installAdapter(async (config) => {
      if (config.url === '/auth/refresh') {
        refreshCalls();
        return responseWith(config, 200, { access_token: 'fresh-token' });
      }
      resourceCalls();
      throw requestError(config, 401);
    });

    await expect(api.get('/always-401')).rejects.toMatchObject({
      response: { status: 401 },
    });

    expect(refreshCalls).toHaveBeenCalledTimes(1);
    expect(resourceCalls).toHaveBeenCalledTimes(2);
    expect(unauthorized).toHaveBeenCalledTimes(1);
  });

  it('retenta direto com o token atual quando o 401 veio de um token antigo', async () => {
    let refreshCalls = 0;
    let resourceCalls = 0;
    let releaseFirst!: () => void;
    let startFirst!: () => void;
    const firstStarted = new Promise<void>((resolve) => {
      startFirst = resolve;
    });
    const firstRelease = new Promise<void>((resolve) => {
      releaseFirst = resolve;
    });

    installAdapter(async (config) => {
      if (config.url === '/auth/refresh') {
        refreshCalls += 1;
        return responseWith(config, 200, { access_token: 'refreshed-token' });
      }
      resourceCalls += 1;
      if (resourceCalls === 1) {
        startFirst();
        await firstRelease;
        throw requestError(config, 401);
      }
      if (config.headers.Authorization === 'Bearer newer-token') {
        return responseWith(config, 200, { ok: true });
      }
      throw requestError(config, 401);
    });

    const request = api.get('/stale-token');
    await firstStarted;

    // O token mudou enquanto a requisição estava em voo (ex.: refresh já
    // concluído em outra chamada). Não deve disparar outro refresh.
    setAccessToken('newer-token');
    releaseFirst();

    const response = await request;

    expect(response.data).toEqual({ ok: true });
    expect(refreshCalls).toBe(0);
    expect(resourceCalls).toBe(2);
    expect(unauthorized).not.toHaveBeenCalled();
  });

  it('não derruba o login novo quando o refresh antigo é abortado pelo login', async () => {
    let refreshCalls = 0;
    let startRefresh!: () => void;
    const refreshStarted = new Promise<void>((resolve) => {
      startRefresh = resolve;
    });

    installAdapter((config) => {
      if (config.url === '/auth/refresh') {
        refreshCalls += 1;
        startRefresh();
        return new Promise<AxiosResponse>((_, reject) => {
          const cancel = () =>
            reject(new AxiosError('canceled', 'ERR_CANCELED', config));
          if (config.signal?.aborted) {
            cancel();
            return;
          }
          config.signal?.addEventListener?.('abort', cancel, { once: true });
        });
      }
      throw requestError(config, 401);
    });

    const request = api.get('/protected');
    await refreshStarted;

    // Login aplica um token novo enquanto o refresh da sessão antiga está em
    // voo; o abort resultante não pode ser tratado como sessão expirada.
    setAccessToken('login-token');

    await expect(request).rejects.toBeTruthy();
    expect(refreshCalls).toBe(1);
    expect(getAccessToken()).toBe('login-token');
    expect(unauthorized).not.toHaveBeenCalled();
  });
});

describe('refresh session generation', () => {
  const originalAdapter = api.defaults.adapter;

  afterEach(() => {
    api.defaults.adapter = originalAdapter;
    clearAccessToken();
    vi.useRealTimers();
  });

  function installAdapter(
    handler: (config: InternalAxiosRequestConfig) => Promise<AxiosResponse>,
  ) {
    api.defaults.adapter = handler as typeof api.defaults.adapter;
  }

  it('não ressuscita o token quando logout ocorre durante o refresh pendente', async () => {
    let refreshConfig!: InternalAxiosRequestConfig;
    let release!: () => void;
    let started!: () => void;
    const startedPromise = new Promise<void>((resolve) => {
      started = resolve;
    });
    const releasePromise = new Promise<void>((resolve) => {
      release = resolve;
    });

    installAdapter(async (config) => {
      refreshConfig = config;
      started();
      await releasePromise;
      return responseWith(config, 200, { access_token: 'stale-token' });
    });

    const pending = refreshAccessToken();
    await startedPromise;

    clearAccessToken();
    release();

    await expect(pending).rejects.toBeTruthy();
    expect(getAccessToken()).toBeNull();
    expect(refreshConfig).toBeDefined();
  });

  it('login durante o refresh pendente prevalece sobre o token antigo', async () => {
    let release!: () => void;
    let started!: () => void;
    const startedPromise = new Promise<void>((resolve) => {
      started = resolve;
    });
    const releasePromise = new Promise<void>((resolve) => {
      release = resolve;
    });

    installAdapter(async (config) => {
      started();
      await releasePromise;
      return responseWith(config, 200, { access_token: 'stale-token' });
    });

    const pending = refreshAccessToken();
    await startedPromise;

    setAccessToken('login-token');
    release();

    await expect(pending).rejects.toBeTruthy();
    expect(getAccessToken()).toBe('login-token');
  });

  it('rejeita no timeout e libera o single-flight para uma nova tentativa', async () => {
    vi.useFakeTimers();
    let calls = 0;

    installAdapter((config) => {
      calls += 1;
      if (calls === 1) {
        return new Promise<AxiosResponse>((_, reject) => {
          config.signal?.addEventListener?.(
            'abort',
            () => reject(new AxiosError('canceled', 'ERR_CANCELED', config)),
            { once: true },
          );
        });
      }
      return Promise.resolve(
        responseWith(config, 200, { access_token: 'fresh-after-timeout' }),
      );
    });

    const pending = refreshAccessToken();
    const rejection = expect(pending).rejects.toBeTruthy();

    await vi.advanceTimersByTimeAsync(REFRESH_TIMEOUT_MS);
    await rejection;

    expect(getAccessToken()).toBeNull();
    // Backend pendurado no refresh: o timeout precisa sinalizar offline, pois
    // o abort gerado em seguida vira ERR_CANCELED e não marcaria nada.
    expect(getBackendOnlineSnapshot()).toBe(false);

    const token = await refreshAccessToken();
    expect(token).toBe('fresh-after-timeout');
    expect(calls).toBe(2);
  });
});
