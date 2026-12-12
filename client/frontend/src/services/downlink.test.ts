import { beforeEach, describe, expect, it, vi, type Mock } from 'vitest';
import { api } from './api';
import {
  MAX_DOWNLINK_BYTES,
  downlinkPayloadBytes,
  downlinkService,
  parseDownlinkJson,
  validateDownlinkPayload,
} from './downlink';

vi.mock('./api', () => ({
  api: {
    post: vi.fn(),
  },
}));

const mocked = api as unknown as Record<'post', Mock>;

const DEV_EUI = '0011223344556677';

describe('downlinkService', () => {
  beforeEach(() => {
    vi.clearAllMocks();
    mocked.post.mockResolvedValue({ data: { status: 'queued' } });
  });

  it('rejects invalid JSON before calling API', async () => {
    await expect(
      downlinkService.send({ dev_eui: DEV_EUI, payload_json: '{' }),
    ).rejects.toThrow('JSON inválido.');
    expect(mocked.post).not.toHaveBeenCalled();
  });

  it('rejects non-object JSON before calling API', async () => {
    for (const payload of ['null', '[1,2]', '42', '"text"', 'true']) {
      await expect(
        downlinkService.send({ dev_eui: DEV_EUI, payload_json: payload }),
      ).rejects.toThrow('O payload deve ser um objeto JSON.');
    }
    expect(mocked.post).not.toHaveBeenCalled();
  });

  it('rejects payloads above 242 bytes before calling API', async () => {
    const payload = JSON.stringify({ data: 'a'.repeat(MAX_DOWNLINK_BYTES) });

    await expect(
      downlinkService.send({ dev_eui: DEV_EUI, payload_json: payload }),
    ).rejects.toThrow(/Payload excede 242 bytes/);
    expect(mocked.post).not.toHaveBeenCalled();
  });

  it('rejects invalid f_port before calling API', async () => {
    for (const fPort of [0, 224, 1.5, Number.NaN]) {
      await expect(
        downlinkService.send({
          dev_eui: DEV_EUI,
          payload_json: '{"cmd":"on"}',
          f_port: fPort,
        }),
      ).rejects.toThrow('FPort deve ser um inteiro entre 1 e 223.');
    }
    expect(mocked.post).not.toHaveBeenCalled();
  });

  it('sends base64 payload to POST /downlinks', async () => {
    const result = await downlinkService.send({
      dev_eui: DEV_EUI,
      payload_json: '{"cmd":"on"}',
    });

    expect(mocked.post).toHaveBeenCalledWith(
      '/downlinks',
      {
        dev_eui: DEV_EUI,
        payload: 'eyJjbWQiOiJvbiJ9',
        f_port: 1,
        confirmed: false,
      },
      { signal: undefined },
    );
    expect(result).toEqual({ status: 'queued' });
  });

  it('encodes UTF-8 characters correctly', async () => {
    await downlinkService.send({
      dev_eui: DEV_EUI,
      payload_json: '{"msg":"olá"}',
    });

    expect(mocked.post).toHaveBeenCalledWith(
      '/downlinks',
      expect.objectContaining({ payload: 'eyJtc2ciOiJvbMOhIn0=' }),
      { signal: undefined },
    );
  });

  it('forwards f_port, confirmed and the abort signal', async () => {
    const controller = new AbortController();

    await downlinkService.send({
      dev_eui: DEV_EUI,
      payload_json: '{"cmd":"off"}',
      f_port: 10,
      confirmed: true,
      signal: controller.signal,
    });

    expect(mocked.post).toHaveBeenCalledWith(
      '/downlinks',
      expect.objectContaining({ f_port: 10, confirmed: true }),
      { signal: controller.signal },
    );
  });

  it('propagates API errors', async () => {
    mocked.post.mockRejectedValue(new Error('Falha no enqueue'));

    await expect(
      downlinkService.send({ dev_eui: DEV_EUI, payload_json: '{"a":1}' }),
    ).rejects.toThrow('Falha no enqueue');
  });
});

describe('parseDownlinkJson', () => {
  it('parses a valid JSON object', () => {
    expect(parseDownlinkJson(' {"a":1} ')).toEqual({ a: 1 });
  });

  it('throws on empty payload', () => {
    expect(() => parseDownlinkJson('  ')).toThrow(
      'Payload JSON é obrigatório.',
    );
  });
});

describe('validateDownlinkPayload', () => {
  it('accepts payloads at the 242-byte limit', () => {
    const prefix = '{"a":"';
    const suffix = '"}';
    const payload = `${prefix}${'a'.repeat(
      MAX_DOWNLINK_BYTES - downlinkPayloadBytes(prefix + suffix),
    )}${suffix}`;

    expect(downlinkPayloadBytes(payload)).toBe(MAX_DOWNLINK_BYTES);
    expect(validateDownlinkPayload(payload)).toEqual({
      a: 'a'.repeat(MAX_DOWNLINK_BYTES - downlinkPayloadBytes(prefix + suffix)),
    });
  });

  it('counts UTF-8 bytes, not characters', () => {
    // 13 caracteres, mas 14 bytes por causa do "á".
    expect('{"msg":"olá"}'.length).toBe(13);
    expect(downlinkPayloadBytes('{"msg":"olá"}')).toBe(14);
  });
});
