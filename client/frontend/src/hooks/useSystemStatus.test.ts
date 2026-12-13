import { act, renderHook } from '@testing-library/react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { useSystemStatus } from './useSystemStatus';
import { checkAllServices, type ServiceHealth } from '../services/health';

vi.mock('../services/health', async (importOriginal) => {
  const actual = await importOriginal<typeof import('../services/health')>();
  return { ...actual, checkAllServices: vi.fn() };
});

const mockedCheckAll = vi.mocked(checkAllServices);

const rows: ServiceHealth[] = [
  {
    id: 'saas',
    name: 'SaaS Backend',
    url: '/health',
    status: 'up',
    latencyMs: 5,
    httpStatus: 200,
    detail: '',
  },
];

async function flush(): Promise<void> {
  await act(async () => {
    await Promise.resolve();
  });
}

beforeEach(() => {
  vi.useFakeTimers();
  mockedCheckAll.mockReset();
  mockedCheckAll.mockResolvedValue(rows);
});

afterEach(() => {
  vi.useRealTimers();
  vi.clearAllMocks();
});

describe('useSystemStatus', () => {
  it('checks immediately and then on every interval', async () => {
    const { result } = renderHook(() => useSystemStatus(1000));
    await flush();

    expect(mockedCheckAll).toHaveBeenCalledTimes(1);
    expect(result.current.services).toEqual(rows);
    expect(result.current.lastUpdated).not.toBeNull();

    await act(async () => {
      await vi.advanceTimersByTimeAsync(1000);
    });
    expect(mockedCheckAll).toHaveBeenCalledTimes(2);
  });

  it('refreshes on demand', async () => {
    const { result } = renderHook(() => useSystemStatus(1000));
    await flush();

    expect(mockedCheckAll).toHaveBeenCalledTimes(1);
    await act(async () => {
      result.current.refresh();
    });
    await flush();

    expect(mockedCheckAll).toHaveBeenCalledTimes(2);
  });

  it('stops the interval when auto refresh is disabled', async () => {
    const { result } = renderHook(() => useSystemStatus(1000));
    await flush();

    await act(async () => {
      result.current.setAutoRefresh(false);
    });
    await flush();

    const callsAfterDisable = mockedCheckAll.mock.calls.length;
    await act(async () => {
      await vi.advanceTimersByTimeAsync(5000);
    });

    expect(mockedCheckAll.mock.calls.length).toBe(callsAfterDisable);
  });
});
