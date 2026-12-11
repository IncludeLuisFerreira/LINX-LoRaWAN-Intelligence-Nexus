import {
  AxiosError,
  type AxiosResponse,
  type InternalAxiosRequestConfig,
} from 'axios';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import {
  api,
  clearAccessToken,
  configureApiRetry,
  getAccessToken,
  getAccessTokenSnapshot,
  getErrorMessage,
  setAccessToken,
  setUnauthorizedHandler,
  subscribeAccessToken,
} from './api';

// O token vive no módulo api.ts; sem este reset ele vazaria entre os casos.
afterEach(() => {
  clearAccessToken();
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

function responseWith(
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

function requestError(
  config: InternalAxiosRequestConfig,
  status?: number,
): AxiosError {
  return new AxiosError(
    status ? `Request failed with status code ${status}` : 'Network Error',
    status ? 'ERR_BAD_RESPONSE' : 'ERR_NETWORK',
    config,
    undefined,
    status ? responseWith(config, status) : undefined,
  );
}

describe('api retry interceptor', () => {
  beforeEach(() => {
    configureApiRetry({ maxRetries: 2, baseDelayMs: 1000 });
    vi.useFakeTimers();
  });

  afterEach(() => {
    configureApiRetry({ maxRetries: 0 });
    vi.useRealTimers();
    setUnauthorizedHandler(null);
  });

  it('retries an idempotent GET on 5xx with 1s/2s backoff', async () => {
    let calls = 0;
    const adapter = vi.fn(async (config: InternalAxiosRequestConfig) => {
      calls += 1;
      if (calls < 3) throw requestError(config, 503);
      return responseWith(config, 200, { ok: true });
    });

    const request = api.get('/retry-5xx', { adapter });
    await vi.advanceTimersByTimeAsync(0);
    await vi.advanceTimersByTimeAsync(1000);
    await vi.advanceTimersByTimeAsync(2000);
    const response = await request;

    expect(response.data).toEqual({ ok: true });
    expect(adapter).toHaveBeenCalledTimes(3);
  });

  it('retries network errors without a response', async () => {
    let calls = 0;
    const adapter = vi.fn(async (config: InternalAxiosRequestConfig) => {
      calls += 1;
      if (calls < 2) throw requestError(config);
      return responseWith(config, 200, { ok: true });
    });

    const request = api.get('/retry-network', { adapter });
    await vi.advanceTimersByTimeAsync(0);
    await vi.advanceTimersByTimeAsync(1000);
    const response = await request;

    expect(response.status).toBe(200);
    expect(adapter).toHaveBeenCalledTimes(2);
  });

  it('gives up after two retries (three attempts total)', async () => {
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
    await assertion;

    expect(adapter).toHaveBeenCalledTimes(3);
  });

  it('does not retry non-idempotent POST on 5xx', async () => {
    const adapter = vi.fn(async (config: InternalAxiosRequestConfig) => {
      throw requestError(config, 503);
    });

    await expect(
      api.post('/retry-post', {}, { adapter }),
    ).rejects.toMatchObject({ response: { status: 503 } });

    expect(adapter).toHaveBeenCalledTimes(1);
  });

  it('does not retry 4xx errors', async () => {
    const adapter = vi.fn(async (config: InternalAxiosRequestConfig) => {
      throw requestError(config, 404);
    });

    await expect(api.get('/retry-404', { adapter })).rejects.toMatchObject({
      response: { status: 404 },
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

    const adapter = vi.fn(async (config: InternalAxiosRequestConfig) => {
      throw requestError(config, 401);
    });

    await expect(api.get('/secured', { adapter })).rejects.toMatchObject({
      response: { status: 401 },
    });

    expect(getAccessToken()).toBeNull();
    expect(listener).toHaveBeenCalledTimes(1);
    unsubscribe();
  });

  it('não deixa token residual em 401 com unauthorizedHandler nulo', async () => {
    vi.stubGlobal('window', { location: { pathname: '/app', href: '/app' } });
    setUnauthorizedHandler(null);
    setAccessToken('residual-jwt');

    const adapter = vi.fn(async (config: InternalAxiosRequestConfig) => {
      throw requestError(config, 401);
    });

    await expect(api.get('/secured', { adapter })).rejects.toMatchObject({
      response: { status: 401 },
    });

    expect(getAccessToken()).toBeNull();
    expect(getAccessTokenSnapshot()).toBeNull();
  });
});
