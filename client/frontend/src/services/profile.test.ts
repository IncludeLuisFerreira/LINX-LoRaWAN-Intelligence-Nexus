import { beforeEach, describe, expect, it, vi, type Mock } from 'vitest';
import { api } from './api';
import { profileService } from './profile';

vi.mock('./api', () => ({
  api: { get: vi.fn(), patch: vi.fn() },
}));

const mocked = api as unknown as Record<'get' | 'patch', Mock>;

describe('profileService', () => {
  beforeEach(() => vi.clearAllMocks());

  it('loads the current profile', async () => {
    const profile = {
      id: 'u1',
      email: 'me@example.com',
      is_admin: false,
      is_active: true,
      email_verified: true,
      note: '',
      created_at: '2026-01-01T00:00:00Z',
      updated_at: '2026-01-01T00:00:00Z',
    };
    mocked.get.mockResolvedValue({ data: profile });

    const result = await profileService.get();

    expect(mocked.get).toHaveBeenCalledWith('/me');
    expect(result).toEqual(profile);
  });

  it('updates the current profile', async () => {
    const payload = { email: 'novo@example.com', note: 'Apelido' };
    mocked.patch.mockResolvedValue({ data: { id: 'u1', ...payload } });

    const result = await profileService.update(payload);

    expect(mocked.patch).toHaveBeenCalledWith('/me', payload);
    expect(result).toEqual({ id: 'u1', ...payload });
  });
});
