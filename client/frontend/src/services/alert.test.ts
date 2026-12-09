import { beforeEach, describe, expect, it, vi, type Mock } from 'vitest';
import { api } from './api';
import { alertService, sortAlertsDesc } from './alert';

vi.mock('./api', () => ({
  api: {
    get: vi.fn(),
  },
}));

const mocked = api as unknown as Record<'get', Mock>;

describe('alertService', () => {
  beforeEach(() => vi.clearAllMocks());

  it('lists alerts with GET /alerts and normalizes id/alert_id', async () => {
    mocked.get.mockResolvedValue({
      data: [
        {
          id: 'a1',
          rule_id: 'r1',
          dev_eui: '0011223344556677',
          triggered_at: '2026-01-01T10:00:00Z',
          message: 'temp alta',
        },
        {
          alert_id: 'a2',
          rule_id: 'r2',
          dev_eui: '8899aabbccddeeff',
          triggered_at: '2026-01-01T12:00:00Z',
          message: 'umidade baixa',
        },
      ],
    });

    const result = await alertService.list();

    expect(mocked.get).toHaveBeenCalledWith('/alerts');
    expect(result.map((a) => a.alert_id)).toEqual(['a2', 'a1']);
  });

  it('sorts alerts by triggered_at desc', () => {
    const sorted = sortAlertsDesc([
      {
        alert_id: 'old',
        rule_id: 'r1',
        dev_eui: '0011223344556677',
        triggered_at: '2026-01-01T10:00:00Z',
        message: 'old',
      },
      {
        alert_id: 'new',
        rule_id: 'r1',
        dev_eui: '0011223344556677',
        triggered_at: '2026-01-01T11:00:00Z',
        message: 'new',
      },
    ]);

    expect(sorted.map((a) => a.alert_id)).toEqual(['new', 'old']);
  });
});
