import { beforeEach, describe, expect, it, vi, type Mock } from 'vitest';
import { api } from './api';
import { downlinkService, parseDownlinkJson } from './downlink';

vi.mock('./api', () => ({
  api: {
    post: vi.fn(),
  },
}));

const mocked = api as unknown as Record<'post', Mock>;

describe('downlinkService', () => {
  beforeEach(() => vi.clearAllMocks());

  it('rejects invalid JSON before calling API', async () => {
    await expect(
      downlinkService.send({ dev_eui: '0011223344556677', payload_json: '{' }),
    ).rejects.toThrow('JSON inválido.');
    expect(mocked.post).not.toHaveBeenCalled();
  });

  it('sends base64 payload to POST /downlinks', async () => {
    mocked.post.mockResolvedValue({ data: { status: 'queued' } });

    const result = await downlinkService.send({
      dev_eui: '0011223344556677',
      payload_json: '{"cmd":"on"}',
    });

    expect(mocked.post).toHaveBeenCalledWith('/downlinks', {
      dev_eui: '0011223344556677',
      payload: btoa('{"cmd":"on"}'),
      f_port: 1,
      confirmed: false,
    });
    expect(result).toEqual({ status: 'queued' });
  });
});

describe('parseDownlinkJson', () => {
  it('parses valid JSON', () => {
    expect(parseDownlinkJson(' {"a":1} ')).toEqual({ a: 1 });
  });

  it('throws on empty payload', () => {
    expect(() => parseDownlinkJson('  ')).toThrow(
      'Payload JSON é obrigatório.',
    );
  });
});
