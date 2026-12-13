import { afterAll, afterEach, beforeAll, describe, expect, it } from 'vitest';
import { http, HttpResponse } from 'msw';
import { setupServer } from 'msw/node';
import {
  checkAllServices,
  checkServiceHealth,
  getHealthServices,
  initialHealthState,
  type HealthServiceConfig,
} from './health';

const server = setupServer(
  http.get('http://health.test/ok', () =>
    HttpResponse.json({ status: 'ok', db: true }),
  ),
  http.get('http://health.test/degraded', () =>
    HttpResponse.json({ status: 'degraded', db: false }, { status: 503 }),
  ),
  http.get('http://health.test/html', () =>
    HttpResponse.html('<!doctype html><html></html>'),
  ),
  http.get('http://health.test/offline', () => HttpResponse.error()),
);

beforeAll(() => server.listen({ onUnhandledRequest: 'error' }));
afterEach(() => server.resetHandlers());
afterAll(() => server.close());

const service = (url: string, name = 'Serviço'): HealthServiceConfig => ({
  id: 'svc',
  name,
  url,
});

describe('checkServiceHealth', () => {
  it('marks a 200 JSON response as up', async () => {
    const result = await checkServiceHealth(service('http://health.test/ok'));

    expect(result.status).toBe('up');
    expect(result.httpStatus).toBe(200);
    expect(result.latencyMs).toBeTypeOf('number');
    expect(result.detail).toBe('');
  });

  it('marks a 503/degraded response as down with the HTTP status', async () => {
    const result = await checkServiceHealth(
      service('http://health.test/degraded'),
    );

    expect(result.status).toBe('down');
    expect(result.httpStatus).toBe(503);
    expect(result.detail).toBe('Serviço degradado');
  });

  it('treats the SPA index.html fallback (200 text/html) as down', async () => {
    const result = await checkServiceHealth(service('http://health.test/html'));

    expect(result.status).toBe('down');
    expect(result.httpStatus).toBe(200);
    expect(result.detail).toContain('HTML');
  });

  it('marks a network failure as down without an HTTP status', async () => {
    const result = await checkServiceHealth(
      service('http://health.test/offline'),
    );

    expect(result.status).toBe('down');
    expect(result.httpStatus).toBeNull();
    expect(result.detail).not.toBe('');
  });

  it('marks an unconfigured service as unknown without requesting it', async () => {
    // `onUnhandledRequest: 'error'` garante que nenhuma chamada foi feita.
    const result = await checkServiceHealth(service(''));

    expect(result.status).toBe('unknown');
    expect(result.httpStatus).toBeNull();
    expect(result.detail).toBe('URL não configurada');
  });
});

describe('checkAllServices', () => {
  it('checks every service and preserves the configured order', async () => {
    const results = await checkAllServices([
      service('http://health.test/ok', 'SaaS'),
      service('http://health.test/offline', 'Agente'),
      service('', 'ChirpStack'),
    ]);

    expect(results.map((row) => row.name)).toEqual([
      'SaaS',
      'Agente',
      'ChirpStack',
    ]);
    expect(results.map((row) => row.status)).toEqual(['up', 'down', 'unknown']);
  });
});

describe('getHealthServices / initialHealthState', () => {
  it('lists the three expected services with the SaaS health default', () => {
    const services = getHealthServices();

    expect(services.map((row) => row.name)).toEqual([
      'SaaS Backend',
      'Client Agent',
      'ChirpStack',
    ]);
    expect(services[0].url).toBe('/health');
  });

  it('starts every service as unknown until the first check', () => {
    const state = initialHealthState([
      service('http://health.test/ok', 'SaaS'),
      service('', 'Agente'),
    ]);

    expect(state.map((row) => row.status)).toEqual(['unknown', 'unknown']);
    expect(state[1].detail).toBe('URL não configurada');
  });
});
