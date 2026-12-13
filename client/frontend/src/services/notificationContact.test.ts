import { beforeEach, describe, expect, it, vi, type Mock } from 'vitest';
import { api } from './api';
import { notificationContactService } from './notificationContact';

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

const base = '/applications/app-1/notification-contacts';

describe('notificationContactService', () => {
  beforeEach(() => vi.clearAllMocks());

  it('lists contacts', async () => {
    const contacts = [
      { id: 'c1', channel: 'email', label: 'Ops', value: 'ops@x' },
    ];
    mocked.get.mockResolvedValue({ data: contacts });

    const result = await notificationContactService.list('app-1');

    expect(mocked.get).toHaveBeenCalledWith(base);
    expect(result).toEqual(contacts);
  });

  it('creates a contact', async () => {
    const payload = {
      channel: 'telegram' as const,
      label: null,
      value: '123',
    };
    mocked.post.mockResolvedValue({ data: { id: 'c1', ...payload } });

    const result = await notificationContactService.create('app-1', payload);

    expect(mocked.post).toHaveBeenCalledWith(base, payload);
    expect(result).toEqual({ id: 'c1', ...payload });
  });

  it('updates and removes a contact', async () => {
    mocked.patch.mockResolvedValue({ data: { id: 'c1' } });
    mocked.delete.mockResolvedValue({ data: undefined });

    await notificationContactService.update('app-1', 'c1', {
      label: 'X',
    });
    await notificationContactService.remove('app-1', 'c1');

    expect(mocked.patch).toHaveBeenCalledWith(`${base}/c1`, { label: 'X' });
    expect(mocked.delete).toHaveBeenCalledWith(`${base}/c1`);
  });
});
