import { beforeEach, describe, expect, it, vi, type Mock } from 'vitest';
import { api } from './api';
import {
  apiCredentialService,
  DEFAULT_API_CREDENTIAL_SCOPES,
} from './apiCredential';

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

const credential = {
  id: 'cred-1',
  name: 'Integração ERP',
  key_prefix: 'linx_live_ab12',
  scopes: ['apps:read'],
  expires_at: null,
  revoked_at: null,
  last_used_at: null,
  created_at: '2026-12-12T00:00:00Z',
};

describe('apiCredentialService', () => {
  beforeEach(() => vi.clearAllMocks());

  it('lists credentials of an application', async () => {
    mocked.get.mockResolvedValue({ data: [credential] });

    const result = await apiCredentialService.list('t1', 'a1');

    expect(mocked.get).toHaveBeenCalledWith(
      '/tenant/t1/applications/a1/credentials',
    );
    expect(result).toEqual([credential]);
  });

  it('creates a credential and returns the full key once', async () => {
    const created = { ...credential, key: 'linx_live_ab12_secret' };
    mocked.post.mockResolvedValue({ data: created });

    const result = await apiCredentialService.create('t1', 'a1', {
      name: 'Integração ERP',
      scopes: [...DEFAULT_API_CREDENTIAL_SCOPES],
    });

    expect(mocked.post).toHaveBeenCalledWith(
      '/tenant/t1/applications/a1/credentials',
      { name: 'Integração ERP', scopes: [...DEFAULT_API_CREDENTIAL_SCOPES] },
    );
    expect(result.key).toBe('linx_live_ab12_secret');
  });

  it('rotates a credential through its rotate route', async () => {
    const rotated = { ...credential, key: 'linx_live_new_secret' };
    mocked.post.mockResolvedValue({ data: rotated });

    const result = await apiCredentialService.rotate('t1', 'a1', 'cred-1');

    expect(mocked.post).toHaveBeenCalledWith(
      '/tenant/t1/applications/a1/credentials/cred-1/rotate',
    );
    expect(result.key).toBe('linx_live_new_secret');
  });

  it('revokes a credential with DELETE', async () => {
    mocked.delete.mockResolvedValue({ data: null });

    await apiCredentialService.revoke('t1', 'a1', 'cred-1');

    expect(mocked.delete).toHaveBeenCalledWith(
      '/tenant/t1/applications/a1/credentials/cred-1',
    );
  });
});
