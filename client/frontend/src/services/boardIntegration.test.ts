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
  token_prefix: 'linx_brd_abcd1234',
  created_at: '2026-12-14T10:00:00Z',
  updated_at: '2026-12-14T10:00:00Z',
};

describe('boardIntegrationService', () => {
  beforeEach(() => vi.clearAllMocks());

  it('lists integrations with pagination without exposing a token', async () => {
    mocked.get.mockResolvedValue({ data: [integration] });

    const result = await boardIntegrationService.list('t1', 'a1');

    expect(mocked.get).toHaveBeenCalledWith(
      '/tenant/t1/applications/a1/board-integrations',
      { params: { skip: 0, limit: 100 } },
    );
    expect(result).toEqual([integration]);
    expect(
      (result[0] as unknown as Record<string, unknown>).token,
    ).toBeUndefined();
  });

  it('creates the integration and returns the token once with endpoint_path', async () => {
    const created = {
      ...integration,
      token: 'linx_brd_secret_once',
      endpoint_path: '/ext/telemetry',
    };
    mocked.post.mockResolvedValue({ data: created });

    const result = await boardIntegrationService.create('t1', 'a1', {
      kind: 'thingsboard',
      enabled: true,
    });

    expect(mocked.post).toHaveBeenCalledWith(
      '/tenant/t1/applications/a1/board-integrations',
      { kind: 'thingsboard', enabled: true },
    );
    expect(result).toEqual(created);
  });

  it('rotates the token via rotate-token endpoint', async () => {
    const rotated = {
      token: 'linx_brd_rotated_secret',
      token_prefix: 'linx_brd_rotated',
      endpoint_path: '/ext/telemetry',
    };
    mocked.post.mockResolvedValue({ data: rotated });

    const result = await boardIntegrationService.rotateToken(
      't1',
      'a1',
      'bi-1',
    );

    expect(mocked.post).toHaveBeenCalledWith(
      '/tenant/t1/applications/a1/board-integrations/bi-1/rotate-token',
    );
    expect(result).toEqual(rotated);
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

  it('removes integration and no longer exposes deliveries', async () => {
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
