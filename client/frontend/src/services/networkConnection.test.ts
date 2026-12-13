import { beforeEach, describe, expect, it, vi, type Mock } from 'vitest';
import { api } from './api';
import { networkConnectionService } from './networkConnection';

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

const connection = {
  id: 'conn-1',
  tenant_id: 't1',
  app_id: 'a1',
  name: 'TTN Europa',
  provider_type: 'ttn',
  status: 'active',
  is_default: true,
  created_at: '2026-12-12T00:00:00Z',
  config: { base_url: 'https://ttn', api_key: '***' },
};

const base = '/tenant/t1/applications/a1/network-connections';

describe('networkConnectionService', () => {
  beforeEach(() => vi.clearAllMocks());

  it('lists connections of an application', async () => {
    mocked.get.mockResolvedValue({ data: [connection] });

    const result = await networkConnectionService.list('t1', 'a1');

    expect(mocked.get).toHaveBeenCalledWith(base);
    expect(result).toEqual([connection]);
  });

  it('creates a connection and returns the ingest token once', async () => {
    const created = {
      ...connection,
      ingest_token: 'linx_ingest_secret',
    };
    mocked.post.mockResolvedValue({ data: created });

    const result = await networkConnectionService.create('t1', 'a1', {
      name: 'TTN Europa',
      provider_type: 'ttn',
      is_default: true,
      config: {
        base_url: 'https://ttn',
        api_key: 'secret',
        application_id: 'app',
      },
    });

    expect(mocked.post).toHaveBeenCalledWith(base, {
      name: 'TTN Europa',
      provider_type: 'ttn',
      is_default: true,
      config: {
        base_url: 'https://ttn',
        api_key: 'secret',
        application_id: 'app',
      },
    });
    expect(result.ingest_token).toBe('linx_ingest_secret');
  });

  it('removes a connection with DELETE', async () => {
    mocked.delete.mockResolvedValue({ data: null });

    await networkConnectionService.remove('t1', 'a1', 'conn-1');

    expect(mocked.delete).toHaveBeenCalledWith(`${base}/conn-1`);
  });

  it('rotates the ingest token through its route', async () => {
    mocked.post.mockResolvedValue({
      data: { ...connection, ingest_token: 'linx_ingest_new' },
    });

    const result = await networkConnectionService.rotateIngestToken(
      't1',
      'a1',
      'conn-1',
    );

    expect(mocked.post).toHaveBeenCalledWith(
      `${base}/conn-1/rotate-ingest-token`,
    );
    expect(result.ingest_token).toBe('linx_ingest_new');
  });
});
