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
  config: {},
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

  it('creates integration shell with kind', async () => {
    mocked.post.mockResolvedValue({ data: integration });

    const result = await boardIntegrationService.create('t1', 'a1', {
      kind: 'thingsboard',
      enabled: true,
    });

    expect(mocked.post).toHaveBeenCalledWith(
      '/tenant/t1/applications/a1/board-integrations',
      { kind: 'thingsboard', enabled: true },
    );
    expect(result.kind).toBe('thingsboard');
  });

  it('patches only enabled', async () => {
    mocked.patch.mockResolvedValue({ data: integration });

    await boardIntegrationService.patch('t1', 'a1', 'bi-1', {
      enabled: false,
    });

    expect(mocked.patch).toHaveBeenCalledWith(
      '/tenant/t1/applications/a1/board-integrations/bi-1',
      { enabled: false },
    );
  });

  it('removes integration', async () => {
    mocked.delete.mockResolvedValue({ data: null });

    await boardIntegrationService.remove('t1', 'a1', 'bi-1');

    expect(mocked.delete).toHaveBeenCalledWith(
      '/tenant/t1/applications/a1/board-integrations/bi-1',
    );
    expect(
      (boardIntegrationService as Record<string, unknown>).listDeliveries,
    ).toBeUndefined();
  });
});
