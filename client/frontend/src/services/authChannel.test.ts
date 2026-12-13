// @vitest-environment jsdom
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { AUTH_CHANNEL_NAME, broadcastLogout, subscribeAuthChannel } from './authChannel';

class FakeBroadcastChannel {
  static instances: FakeBroadcastChannel[] = [];
  onmessage: ((ev: MessageEvent) => void) | null = null;
  name: string;
  closed = false;

  constructor(name: string) {
    this.name = name;
    FakeBroadcastChannel.instances.push(this);
  }

  postMessage(data: unknown) {
    for (const inst of FakeBroadcastChannel.instances) {
      if (inst !== this && inst.name === this.name) {
        inst.onmessage?.({ data } as MessageEvent);
      }
    }
  }

  close() {
    this.closed = true;
  }
}

function installFakeChannel(): void {
  FakeBroadcastChannel.instances = [];
  vi.stubGlobal('BroadcastChannel', FakeBroadcastChannel);
}

describe('authChannel', () => {
  beforeEach(() => {
    installFakeChannel();
  });

  afterEach(() => {
    vi.unstubAllGlobals();
  });

  it('broadcastLogout posts { type: "logout" } to the other channel instances', () => {
    const onLogout = vi.fn();
    const unsubscribe = subscribeAuthChannel(onLogout);

    broadcastLogout();

    expect(onLogout).toHaveBeenCalledTimes(1);
    expect(FakeBroadcastChannel.instances.every((inst) => inst.name === AUTH_CHANNEL_NAME)).toBe(true);

    unsubscribe();
  });

  it('subscribeAuthChannel ignores messages of another type', () => {
    const onLogout = vi.fn();
    const unsubscribe = subscribeAuthChannel(onLogout);
    const sender = new FakeBroadcastChannel(AUTH_CHANNEL_NAME);

    sender.postMessage({ type: 'refresh' });

    expect(onLogout).not.toHaveBeenCalled();

    unsubscribe();
  });

  it('cleanup closes the subscribed channel', () => {
    const unsubscribe = subscribeAuthChannel(vi.fn());
    const subscribed = FakeBroadcastChannel.instances[0];

    unsubscribe();

    expect(subscribed.closed).toBe(true);
  });

  it('is a safe no-op when BroadcastChannel is unavailable', () => {
    vi.stubGlobal('BroadcastChannel', undefined);
    const onLogout = vi.fn();

    expect(() => broadcastLogout()).not.toThrow();
    const unsubscribe = subscribeAuthChannel(onLogout);
    expect(() => unsubscribe()).not.toThrow();
    expect(onLogout).not.toHaveBeenCalled();
  });
});
