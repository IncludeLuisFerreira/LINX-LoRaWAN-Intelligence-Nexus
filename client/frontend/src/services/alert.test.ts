import { beforeEach, describe, expect, it, vi, type Mock } from 'vitest';
import { api } from './api';
import { alertService, sortAlertsDesc, type AlertEvent } from './alert';

vi.mock('./api', () => ({
  api: {
    get: vi.fn(),
  },
}));

const mocked = api as unknown as Record<'get', Mock>;

const alert = (id: string, triggeredAt: string): AlertEvent => ({
  alert_id: id,
  rule_id: 'r1',
  dev_eui: '0011223344556677',
  triggered_at: triggeredAt,
  message: id,
});

describe('alertService', () => {
  beforeEach(() => vi.clearAllMocks());

  it('lists alerts with GET /alerts and normalizes id/alert_id', async () => {
    const controller = new AbortController();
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

    const result = await alertService.list({ signal: controller.signal });

    expect(mocked.get).toHaveBeenCalledWith('/alerts', {
      params: { skip: 0, limit: 100 },
      signal: controller.signal,
    });
    expect(result.map((a) => a.alert_id)).toEqual(['a2', 'a1']);
  });

  it('fetches every page using skip/limit', async () => {
    const page = (start: number, length: number) =>
      Array.from({ length }, (_, index) => ({
        id: `a${start + index}`,
        rule_id: 'r1',
        dev_eui: '0011223344556677',
        triggered_at: '2026-01-01T10:00:00Z',
        message: 'alerta',
      }));
    mocked.get
      .mockResolvedValueOnce({ data: page(0, 100) })
      .mockResolvedValueOnce({ data: page(100, 2) });

    const result = await alertService.list();

    expect(result).toHaveLength(102);
    expect(mocked.get).toHaveBeenLastCalledWith('/alerts', {
      params: { skip: 100, limit: 100 },
      signal: undefined,
    });
  });

  it('discards records without a usable identifier', async () => {
    mocked.get.mockResolvedValue({
      data: [
        {
          rule_id: 'r1',
          dev_eui: '0011223344556677',
          triggered_at: '2026-01-01T10:00:00Z',
          message: 'sem id',
        },
        {
          id: '',
          rule_id: 'r1',
          dev_eui: '0011223344556677',
          triggered_at: '2026-01-01T10:00:00Z',
          message: 'id vazio',
        },
        {
          id: 'a1',
          rule_id: 'r1',
          dev_eui: '0011223344556677',
          triggered_at: '2026-01-01T10:00:00Z',
          message: 'válido',
        },
      ],
    });

    const result = await alertService.list();

    expect(result.map((item) => item.alert_id)).toEqual(['a1']);
  });

  it('prefers the canonical id over the legacy alert_id', async () => {
    mocked.get.mockResolvedValue({
      data: [
        {
          id: 'canonical',
          alert_id: 'legacy',
          rule_id: 'r1',
          dev_eui: '0011223344556677',
          triggered_at: '2026-01-01T10:00:00Z',
          message: 'temp alta',
        },
      ],
    });

    const result = await alertService.list();

    expect(result.map((item) => item.alert_id)).toEqual(['canonical']);
  });

  it('polls incrementally with a single since request', async () => {
    mocked.get.mockResolvedValue({
      data: [
        {
          id: 'old',
          rule_id: 'r1',
          dev_eui: '0011223344556677',
          triggered_at: '2026-01-01T10:00:00Z',
          message: 'antigo',
        },
        {
          id: 'new',
          rule_id: 'r1',
          dev_eui: '0011223344556677',
          triggered_at: '2026-01-01T12:00:00Z',
          message: 'novo',
        },
      ],
    });

    const result = await alertService.listSince('2026-01-01T11:00:00Z');

    expect(mocked.get).toHaveBeenCalledTimes(1);
    expect(mocked.get).toHaveBeenCalledWith('/alerts', {
      params: { since: '2026-01-01T11:00:00Z', skip: 0, limit: 100 },
      signal: undefined,
    });
    expect(result.map((item) => item.alert_id)).toEqual(['new']);
  });

  it('rejects a non-array payload instead of paginating forever', async () => {
    mocked.get.mockResolvedValue({ data: { items: [] } });

    await expect(alertService.list()).rejects.toThrow(
      'Resposta inválida do servidor ao listar alertas.',
    );
  });

  it('sorts alerts by triggered_at desc', () => {
    const sorted = sortAlertsDesc([
      alert('old', '2026-01-01T10:00:00Z'),
      alert('new', '2026-01-01T11:00:00Z'),
    ]);

    expect(sorted.map((a) => a.alert_id)).toEqual(['new', 'old']);
  });

  it('places alerts with an invalid triggered_at at the end', () => {
    const sorted = sortAlertsDesc([
      alert('invalid', 'not-a-date'),
      alert('new', '2026-01-01T11:00:00Z'),
      alert('old', '2026-01-01T10:00:00Z'),
    ]);

    expect(sorted.map((a) => a.alert_id)).toEqual(['new', 'old', 'invalid']);
  });
});
