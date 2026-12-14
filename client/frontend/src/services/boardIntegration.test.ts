import { beforeEach, describe, expect, it, vi, type Mock } from 'vitest';
import { api } from './api';
import { boardIntegrationService } from './boardIntegration';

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

const integration = {
  id: 'bi-1',
  application_id: 'a1',
  kind: 'thingsboard',
  enabled: true,
  config: { base_url: 'https://tb', mode: 'device_token' },
  has_credentials: true,
  device_euis: ['aabb'],
  created_at: '2026-12-14T10:00:00Z',
  updated_at: '2026-12-14T10:00:00Z',
};

describe('boardIntegrationService', () => {
  beforeEach(() => vi.clearAllMocks());

  it('lists integrations with pagination', async () => {
    mocked.get.mockResolvedValue({ data: [integration] });

    const result = await boardIntegrationService.list('t1', 'a1');

    expect(mocked.get).toHaveBeenCalledWith(
      '/tenant/t1/applications/a1/board-integrations',
      { params: { skip: 0, limit: 100 } },
    );
    expect(result).toEqual([integration]);
  });

  it('creates integration with per-device tokens', async () => {
    mocked.post.mockResolvedValue({ data: integration });

    const result = await boardIntegrationService.create('t1', 'a1', {
      kind: 'thingsboard',
      config: { base_url: 'https://tb', mode: 'device_token' },
      credentials: { device_tokens: { aabb: 'tok' } },
    });

    expect(mocked.post).toHaveBeenCalledWith(
      '/tenant/t1/applications/a1/board-integrations',
      {
        kind: 'thingsboard',
        config: { base_url: 'https://tb', mode: 'device_token' },
        credentials: { device_tokens: { aabb: 'tok' } },
      },
    );
    expect(result.has_credentials).toBe(true);
  });

  it('patches with merge and removal fields', async () => {
    mocked.patch.mockResolvedValue({ data: integration });

    await boardIntegrationService.patch('t1', 'a1', 'bi-1', {
      credentials: { device_tokens: { aabb: 'novo' } },
      remove_device_euis: ['ccdd'],
      enabled: false,
    });

    expect(mocked.patch).toHaveBeenCalledWith(
      '/tenant/t1/applications/a1/board-integrations/bi-1',
      {
        credentials: { device_tokens: { aabb: 'novo' } },
        remove_device_euis: ['ccdd'],
        enabled: false,
      },
    );
  });

  it('removes integration and lists deliveries', async () => {
    mocked.delete.mockResolvedValue({ data: null });
    mocked.get.mockResolvedValue({ data: [] });

    await boardIntegrationService.remove('t1', 'a1', 'bi-1');
    await boardIntegrationService.listDeliveries('t1', 'a1', 'bi-1');

    expect(mocked.delete).toHaveBeenCalledWith(
      '/tenant/t1/applications/a1/board-integrations/bi-1',
    );
    expect(mocked.get).toHaveBeenCalledWith(
      '/tenant/t1/applications/a1/board-integrations/bi-1/deliveries',
      { params: { limit: 20 } },
    );
  });
});
