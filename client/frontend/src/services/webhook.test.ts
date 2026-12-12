import { beforeEach, describe, expect, it, vi, type Mock } from 'vitest';
import { api } from './api';
import { webhookService } from './webhook';

vi.mock('./api', () => ({
  api: {
    get: vi.fn(),
    post: vi.fn(),
    patch: vi.fn(),
    delete: vi.fn(),
  },
}));

const mocked = api as unknown as Record<
  'get' | 'post' | 'patch' | 'delete',
  Mock
>;

const endpoint = {
  id: 'wh-1',
  application_id: 'a1',
  url: 'https://example.com/hook',
  events: ['up'],
  enabled: true,
  created_at: '2026-12-12T10:00:00Z',
  updated_at: '2026-12-12T10:00:00Z',
};

describe('webhookService', () => {
  beforeEach(() => vi.clearAllMocks());

  it('lists webhook endpoints with pagination', async () => {
    mocked.get.mockResolvedValue({ data: [endpoint] });

    const result = await webhookService.list('t1', 'a1');

    expect(mocked.get).toHaveBeenCalledWith(
      '/tenant/t1/applications/a1/webhooks',
      { params: { skip: 0, limit: 100 } },
    );
    expect(result).toEqual([endpoint]);
  });

  it('creates a webhook and returns the secret once', async () => {
    const created = { ...endpoint, secret: 'whsec_123' };
    mocked.post.mockResolvedValue({ data: created });

    const result = await webhookService.create('t1', 'a1', {
      url: endpoint.url,
      events: ['up'],
    });

    expect(mocked.post).toHaveBeenCalledWith(
      '/tenant/t1/applications/a1/webhooks',
      { url: endpoint.url, events: ['up'] },
    );
    expect(result.secret).toBe('whsec_123');
  });

  it('patches a webhook endpoint', async () => {
    const updated = { ...endpoint, enabled: false };
    mocked.patch.mockResolvedValue({ data: updated });

    const result = await webhookService.patch('t1', 'a1', 'wh-1', {
      enabled: false,
    });

    expect(mocked.patch).toHaveBeenCalledWith(
      '/tenant/t1/applications/a1/webhooks/wh-1',
      { enabled: false },
    );
    expect(result.enabled).toBe(false);
  });

  it('removes a webhook endpoint with DELETE', async () => {
    mocked.delete.mockResolvedValue({ data: null });

    await webhookService.remove('t1', 'a1', 'wh-1');

    expect(mocked.delete).toHaveBeenCalledWith(
      '/tenant/t1/applications/a1/webhooks/wh-1',
    );
  });

  it('lists deliveries of a webhook endpoint', async () => {
    const delivery = {
      id: 1,
      webhook_id: 'wh-1',
      application_id: 'a1',
      event_id: 'evt-1',
      event_type: 'up',
      status: 'success',
      attempts: 1,
      last_status_code: 200,
      last_error: null,
      next_attempt_at: null,
      created_at: '2026-12-12T10:00:00Z',
      completed_at: '2026-12-12T10:00:01Z',
    };
    mocked.get.mockResolvedValue({ data: [delivery] });

    const result = await webhookService.listDeliveries('t1', 'a1', 'wh-1');

    expect(mocked.get).toHaveBeenCalledWith(
      '/tenant/t1/applications/a1/webhooks/wh-1/deliveries',
      { params: { skip: 0, limit: 100 } },
    );
    expect(result).toEqual([delivery]);
  });
});
