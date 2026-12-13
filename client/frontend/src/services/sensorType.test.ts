import { beforeEach, describe, expect, it, vi, type Mock } from 'vitest';
import { api } from './api';
import { sensorTypeService } from './sensorType';

vi.mock('./api', () => ({
  api: {
    get: vi.fn(),
    post: vi.fn(),
    patch: vi.fn(),
    delete: vi.fn(),
  },
}));

const mocked = api as unknown as Record<'get', Mock>;

describe('sensorTypeService', () => {
  beforeEach(() => vi.clearAllMocks());

  it('lists sensor types from GET /sensor-types', async () => {
    mocked.get.mockResolvedValue({
      data: [{ id: 'temperature', label: 'Temperatura', fields: [] }],
    });

    const types = await sensorTypeService.list();

    expect(mocked.get).toHaveBeenCalledWith('/sensor-types');
    expect(types[0].id).toBe('temperature');
  });
});
