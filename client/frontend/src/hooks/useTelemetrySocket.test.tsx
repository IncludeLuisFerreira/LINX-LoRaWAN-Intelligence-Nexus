import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { act, render, screen, waitFor } from '@testing-library/react';
import { useTelemetrySocket } from './useTelemetrySocket';
import { fetchWsTicket, type TelemetryItem } from '../services/telemetry';

vi.mock('../services/telemetry', async (importOriginal) => {
  const actual =
    await importOriginal<typeof import('../services/telemetry')>();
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
  await waitFor(() =>
    expect(FakeWebSocket.instances).toHaveLength(count),
  );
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
    const { unmount } = render(
      <Probe appId="app-1" onMessage={vi.fn()} />,
    );
    await waitForSocketCount(1);
    const socket = FakeWebSocket.instances[0];

    unmount();

    expect(socket.close).toHaveBeenCalled();
  });

  it('reopens with a new ticket when appId changes', async () => {
    const { rerender } = render(
      <Probe appId="app-1" onMessage={vi.fn()} />,
    );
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
    const { rerender } = render(
      <Probe appId="app-1" onMessage={vi.fn()} />,
    );
    await waitForSocketCount(1);
    act(() => FakeWebSocket.instances[0].onopen?.());

    rerender(<Probe appId="app-2" onMessage={vi.fn()} />);

    expect(screen.getByTestId('status')).toHaveTextContent('connecting');
  });

  it('ignores events from a socket replaced by an appId change', async () => {
    const { rerender } = render(
      <Probe appId="app-1" onMessage={vi.fn()} />,
    );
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
