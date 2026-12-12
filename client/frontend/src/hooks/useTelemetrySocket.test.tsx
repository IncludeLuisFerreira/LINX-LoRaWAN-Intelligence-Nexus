import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { act, render, screen, waitFor } from '@testing-library/react';
import {
  reconnectDelayMs,
  SOCKET_STABLE_CONNECTION_MS,
  useTelemetrySocket,
} from './useTelemetrySocket';
import { fetchWsTicket, type TelemetryItem } from '../services/telemetry';

vi.mock('../services/telemetry', async (importOriginal) => {
  const actual = await importOriginal<typeof import('../services/telemetry')>();
  return { ...actual, fetchWsTicket: vi.fn() };
});

class FakeWebSocket {
  static instances: FakeWebSocket[] = [];
  url: string;
  onmessage: ((event: { data: string }) => void) | null = null;
  onopen: (() => void) | null = null;
  onerror: (() => void) | null = null;
  onclose: (() => void) | null = null;
  close = vi.fn();
  constructor(url: string) {
    this.url = url;
    FakeWebSocket.instances.push(this);
  }
}

function Probe({
  appId,
  onMessage,
}: {
  appId: string;
  onMessage: (item: TelemetryItem) => void;
}) {
  const status = useTelemetrySocket(appId, onMessage);
  return <span data-testid="status">{status}</span>;
}

async function waitForSocketCount(count: number) {
  await waitFor(() => expect(FakeWebSocket.instances).toHaveLength(count));
}

describe('useTelemetrySocket', () => {
  beforeEach(() => {
    FakeWebSocket.instances = [];
    vi.stubGlobal('WebSocket', FakeWebSocket);
    vi.stubGlobal('location', { protocol: 'http:', host: 'localhost' });
    vi.mocked(fetchWsTicket).mockResolvedValue('ticket-1');
  });

  afterEach(() => {
    vi.useRealTimers();
    vi.unstubAllGlobals();
    vi.clearAllMocks();
  });

  it('requests a ticket and opens the socket with it', async () => {
    render(<Probe appId="app-1" onMessage={vi.fn()} />);

    await waitForSocketCount(1);

    expect(fetchWsTicket).toHaveBeenCalledWith('app-1');
    expect(FakeWebSocket.instances[0].url).toBe(
      'ws://localhost/ws/telemetry/app-1?ticket=ticket-1',
    );
  });

  it('delivers a parsed item to the callback', async () => {
    const onMessage = vi.fn();
    render(<Probe appId="app-1" onMessage={onMessage} />);
    await waitForSocketCount(1);

    FakeWebSocket.instances[0].onmessage?.({
      data: '{"time":"t","dev_eui":"aabb","payload":{}}',
    });

    expect(onMessage).toHaveBeenCalledWith(
      expect.objectContaining({ time: 't', dev_eui: 'aabb' }),
    );
  });

  it('ignores invalid JSON without calling the callback', async () => {
    const onMessage = vi.fn();
    render(<Probe appId="app-1" onMessage={onMessage} />);
    await waitForSocketCount(1);

    FakeWebSocket.instances[0].onmessage?.({ data: '{not json' });

    expect(onMessage).not.toHaveBeenCalled();
  });

  it('closes the socket on unmount', async () => {
    const { unmount } = render(<Probe appId="app-1" onMessage={vi.fn()} />);
    await waitForSocketCount(1);
    const socket = FakeWebSocket.instances[0];

    unmount();

    expect(socket.close).toHaveBeenCalled();
  });

  it('reopens with a new ticket when appId changes', async () => {
    const { rerender } = render(<Probe appId="app-1" onMessage={vi.fn()} />);
    await waitForSocketCount(1);
    const first = FakeWebSocket.instances[0];

    vi.mocked(fetchWsTicket).mockResolvedValue('ticket-2');
    rerender(<Probe appId="app-2" onMessage={vi.fn()} />);
    await waitForSocketCount(2);

    expect(first.close).toHaveBeenCalled();
    expect(FakeWebSocket.instances[1].url).toBe(
      'ws://localhost/ws/telemetry/app-2?ticket=ticket-2',
    );
  });

  it('reports offline when the ticket request fails', async () => {
    vi.mocked(fetchWsTicket).mockRejectedValue(new Error('unauthorized'));

    render(<Probe appId="app-1" onMessage={vi.fn()} />);

    await waitFor(() =>
      expect(screen.getByTestId('status')).toHaveTextContent('offline'),
    );
    expect(FakeWebSocket.instances).toHaveLength(0);
  });

  it('does not throw when the socket errors', async () => {
    render(<Probe appId="app-1" onMessage={vi.fn()} />);
    await waitForSocketCount(1);

    expect(() =>
      act(() => FakeWebSocket.instances[0].onerror?.()),
    ).not.toThrow();
  });
});

describe('useTelemetrySocket status', () => {
  beforeEach(() => {
    FakeWebSocket.instances = [];
    vi.stubGlobal('WebSocket', FakeWebSocket);
    vi.stubGlobal('location', { protocol: 'http:', host: 'localhost' });
    vi.mocked(fetchWsTicket).mockResolvedValue('ticket-1');
  });

  afterEach(() => {
    vi.useRealTimers();
    vi.unstubAllGlobals();
    vi.clearAllMocks();
  });

  it('starts in connecting', () => {
    render(<Probe appId="app-1" onMessage={vi.fn()} />);

    expect(screen.getByTestId('status')).toHaveTextContent('connecting');
  });

  it('reports online after the socket opens', async () => {
    render(<Probe appId="app-1" onMessage={vi.fn()} />);
    await waitForSocketCount(1);

    act(() => FakeWebSocket.instances[0].onopen?.());

    expect(screen.getByTestId('status')).toHaveTextContent('online');
  });

  it('reports offline when the socket closes', async () => {
    render(<Probe appId="app-1" onMessage={vi.fn()} />);
    await waitForSocketCount(1);

    act(() => FakeWebSocket.instances[0].onclose?.());

    expect(screen.getByTestId('status')).toHaveTextContent('offline');
  });

  it('reports offline when the socket errors', async () => {
    render(<Probe appId="app-1" onMessage={vi.fn()} />);
    await waitForSocketCount(1);

    act(() => FakeWebSocket.instances[0].onerror?.());

    expect(screen.getByTestId('status')).toHaveTextContent('offline');
  });

  it('falls back to offline when the connection stalls past the timeout', async () => {
    vi.useFakeTimers();
    render(<Probe appId="app-1" onMessage={vi.fn()} />);

    await act(async () => {
      await vi.advanceTimersByTimeAsync(5000);
    });

    expect(screen.getByTestId('status')).toHaveTextContent('offline');
  });

  it('falls back to offline when the ticket fetch never resolves', async () => {
    vi.useFakeTimers();
    vi.mocked(fetchWsTicket).mockReturnValue(new Promise(() => {}));
    const { unmount } = render(<Probe appId="app-1" onMessage={vi.fn()} />);

    expect(screen.getByTestId('status')).toHaveTextContent('connecting');

    await act(async () => {
      await vi.advanceTimersByTimeAsync(5000);
    });

    expect(screen.getByTestId('status')).toHaveTextContent('offline');
    expect(FakeWebSocket.instances).toHaveLength(0);
    unmount();
  });

  it('stays online when it opens before the timeout', async () => {
    vi.useFakeTimers();
    render(<Probe appId="app-1" onMessage={vi.fn()} />);

    await act(async () => {
      await Promise.resolve();
    });
    act(() => FakeWebSocket.instances[0].onopen?.());
    await act(async () => {
      await vi.advanceTimersByTimeAsync(5000);
    });

    expect(screen.getByTestId('status')).toHaveTextContent('online');
  });

  it('resets to connecting when appId changes', async () => {
    const { rerender } = render(<Probe appId="app-1" onMessage={vi.fn()} />);
    await waitForSocketCount(1);
    act(() => FakeWebSocket.instances[0].onopen?.());

    rerender(<Probe appId="app-2" onMessage={vi.fn()} />);

    expect(screen.getByTestId('status')).toHaveTextContent('connecting');
  });

  it('ignores events from a socket replaced by an appId change', async () => {
    const { rerender } = render(<Probe appId="app-1" onMessage={vi.fn()} />);
    await waitForSocketCount(1);
    const stale = FakeWebSocket.instances[0];

    rerender(<Probe appId="app-2" onMessage={vi.fn()} />);
    await waitForSocketCount(2);
    const live = FakeWebSocket.instances[1];

    act(() => live.onopen?.());
    act(() => stale.onclose?.());

    expect(screen.getByTestId('status')).toHaveTextContent('online');
  });
});

describe('useTelemetrySocket reconnect', () => {
  beforeEach(() => {
    FakeWebSocket.instances = [];
    vi.stubGlobal('WebSocket', FakeWebSocket);
    vi.stubGlobal('location', { protocol: 'http:', host: 'localhost' });
    vi.mocked(fetchWsTicket).mockResolvedValue('ticket-1');
  });

  afterEach(() => {
    vi.useRealTimers();
    vi.unstubAllGlobals();
    vi.clearAllMocks();
  });

  async function openFirstSocket() {
    render(<Probe appId="app-1" onMessage={vi.fn()} />);
    await act(async () => {
      await Promise.resolve();
    });
  }

  it('uses the 1s/2s/4s/8s/30s sequence and caps at 30s', () => {
    expect(reconnectDelayMs(0)).toBe(1000);
    expect(reconnectDelayMs(1)).toBe(2000);
    expect(reconnectDelayMs(2)).toBe(4000);
    expect(reconnectDelayMs(3)).toBe(8000);
    expect(reconnectDelayMs(4)).toBe(30000);
    expect(reconnectDelayMs(5)).toBe(30000);
    expect(reconnectDelayMs(10)).toBe(30000);
  });

  it('reconnects following the 1s/2s/4s/8s/30s sequence', async () => {
    vi.useFakeTimers();
    await openFirstSocket();

    const delays = [1000, 2000, 4000, 8000, 30000];
    for (const [index, delay] of delays.entries()) {
      act(() => FakeWebSocket.instances[index].onclose?.());
      await act(async () => {
        await vi.advanceTimersByTimeAsync(delay - 1);
      });
      expect(FakeWebSocket.instances).toHaveLength(index + 1);

      await act(async () => {
        await vi.advanceTimersByTimeAsync(1);
      });
      expect(FakeWebSocket.instances).toHaveLength(index + 2);
    }
  });

  it('reconnects after 1s when the socket closes', async () => {
    vi.useFakeTimers();
    await openFirstSocket();
    expect(FakeWebSocket.instances).toHaveLength(1);

    act(() => FakeWebSocket.instances[0].onclose?.());
    expect(screen.getByTestId('status')).toHaveTextContent('offline');

    await act(async () => {
      await vi.advanceTimersByTimeAsync(999);
    });
    expect(FakeWebSocket.instances).toHaveLength(1);

    await act(async () => {
      await vi.advanceTimersByTimeAsync(1);
    });
    expect(FakeWebSocket.instances).toHaveLength(2);

    act(() => FakeWebSocket.instances[1].onopen?.());
    expect(screen.getByTestId('status')).toHaveTextContent('online');
  });

  it('backs off 1s then 2s when reconnections keep failing', async () => {
    vi.useFakeTimers();
    await openFirstSocket();

    act(() => FakeWebSocket.instances[0].onclose?.());
    await act(async () => {
      await vi.advanceTimersByTimeAsync(1000);
    });
    expect(FakeWebSocket.instances).toHaveLength(2);

    act(() => FakeWebSocket.instances[1].onclose?.());
    await act(async () => {
      await vi.advanceTimersByTimeAsync(1999);
    });
    expect(FakeWebSocket.instances).toHaveLength(2);

    await act(async () => {
      await vi.advanceTimersByTimeAsync(1);
    });
    expect(FakeWebSocket.instances).toHaveLength(3);
  });

  it('resets the backoff after the connection stays stable', async () => {
    vi.useFakeTimers();
    await openFirstSocket();

    act(() => FakeWebSocket.instances[0].onclose?.());
    await act(async () => {
      await vi.advanceTimersByTimeAsync(1000);
    });
    expect(FakeWebSocket.instances).toHaveLength(2);

    act(() => FakeWebSocket.instances[1].onopen?.());
    await act(async () => {
      await vi.advanceTimersByTimeAsync(SOCKET_STABLE_CONNECTION_MS);
    });

    act(() => FakeWebSocket.instances[1].onclose?.());
    await act(async () => {
      await vi.advanceTimersByTimeAsync(1000);
    });

    expect(FakeWebSocket.instances).toHaveLength(3);
  });

  it('keeps the backoff when the connection drops before becoming stable', async () => {
    vi.useFakeTimers();
    await openFirstSocket();

    act(() => FakeWebSocket.instances[0].onclose?.());
    await act(async () => {
      await vi.advanceTimersByTimeAsync(1000);
    });
    expect(FakeWebSocket.instances).toHaveLength(2);

    // Abre e cai antes de SOCKET_STABLE_CONNECTION_MS: o próximo delay é 2s,
    // não 1s.
    act(() => FakeWebSocket.instances[1].onopen?.());
    act(() => FakeWebSocket.instances[1].onclose?.());

    await act(async () => {
      await vi.advanceTimersByTimeAsync(1999);
    });
    expect(FakeWebSocket.instances).toHaveLength(2);

    await act(async () => {
      await vi.advanceTimersByTimeAsync(1);
    });
    expect(FakeWebSocket.instances).toHaveLength(3);
  });

  it('schedules only one reconnect when error and close fire together', async () => {
    vi.useFakeTimers();
    await openFirstSocket();
    const socket = FakeWebSocket.instances[0];

    act(() => {
      socket.onerror?.();
      socket.onclose?.();
    });
    await act(async () => {
      await vi.advanceTimersByTimeAsync(1000);
    });

    expect(FakeWebSocket.instances).toHaveLength(2);
  });

  it('does not reconnect after unmount', async () => {
    vi.useFakeTimers();
    const { unmount } = render(<Probe appId="app-1" onMessage={vi.fn()} />);
    await act(async () => {
      await Promise.resolve();
    });
    act(() => FakeWebSocket.instances[0].onclose?.());

    unmount();
    await act(async () => {
      await vi.advanceTimersByTimeAsync(30000);
    });

    expect(FakeWebSocket.instances).toHaveLength(1);
  });

  it('retries after a failed ticket request', async () => {
    vi.useFakeTimers();
    vi.mocked(fetchWsTicket)
      .mockRejectedValueOnce(new Error('unauthorized'))
      .mockResolvedValueOnce('ticket-2');

    render(<Probe appId="app-1" onMessage={vi.fn()} />);
    await act(async () => {
      await Promise.resolve();
    });
    expect(FakeWebSocket.instances).toHaveLength(0);
    expect(screen.getByTestId('status')).toHaveTextContent('offline');

    await act(async () => {
      await vi.advanceTimersByTimeAsync(1000);
    });

    expect(FakeWebSocket.instances).toHaveLength(1);
    expect(FakeWebSocket.instances[0].url).toContain('ticket=ticket-2');
  });
});
