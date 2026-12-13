import { setupServer } from 'msw/node';
import { afterAll, afterEach, beforeAll, describe, expect, it } from 'vitest';
import { handlers } from './handlers';

const server = setupServer(...handlers);
const base = 'http://localhost:8000/api/v1';
const UUID_RE =
  /^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/i;

beforeAll(() => server.listen({ onUnhandledRequest: 'error' }));
afterEach(() => server.resetHandlers());
afterAll(() => server.close());

function post(url: string, body: unknown) {
  return fetch(url, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(body),
  });
}

async function firstTenantId(): Promise<string> {
  const res = await fetch(`${base}/tenant`);
  const tenants = (await res.json()) as { id: string }[];
  return tenants[0].id;
}

async function firstAppId(): Promise<string> {
  const tenantId = await firstTenantId();
  const res = await fetch(`${base}/tenant/${tenantId}/applications`);
  const apps = (await res.json()) as { id: string }[];
  return apps[0].id;
}

const validDevice = (appId: string, devEui: string) => ({
  dev_eui: devEui,
  app_id: appId,
  join_eui: '1122334455667788',
  app_key: '00112233445566778899aabbccddeeff',
});

describe('tenant handlers', () => {
  it('serves GET /tenant and returns UUID ids', async () => {
    const res = await fetch(`${base}/tenant`);
    const tenants = (await res.json()) as { id: string }[];

    expect(res.status).toBe(200);
    expect(tenants.length).toBeGreaterThan(0);
    for (const tenant of tenants) expect(tenant.id).toMatch(UUID_RE);
  });

  it('accepts POST /tenant/ (trailing slash) and returns 201 + Location', async () => {
    const res = await post(`${base}/tenant/`, { name: 'Novo Tenant' });
    const body = (await res.json()) as { id: string; description: string };

    expect(res.status).toBe(201);
    expect(body.description).toBe('');
    expect(body.id).toMatch(UUID_RE);
    expect(res.headers.get('Location')).toBe(`${base}/tenant/${body.id}`);
  });

  it('returns 404 with detail for an unknown tenant', async () => {
    const res = await fetch(`${base}/tenant/${crypto.randomUUID()}`);
    const body = (await res.json()) as { detail: string };

    expect(res.status).toBe(404);
    expect(body.detail).toBe('Tenant not found!');
  });
});

describe('application handlers', () => {
  it('creates an app under a tenant with 201 + Location and a UUID id', async () => {
    const tenantId = await firstTenantId();
    const res = await post(`${base}/tenant/${tenantId}/applications`, {
      name: 'Nova App',
    });
    const body = (await res.json()) as { id: string; description: string };

    expect(res.status).toBe(201);
    expect(body.id).toMatch(UUID_RE);
    expect(body.description).toBe('');
    expect(res.headers.get('Location')).toBe(
      `${base}/tenant/${tenantId}/applications/${body.id}`,
    );
  });

  it('rejects clearing description with 422 on PATCH', async () => {
    const tenantId = await firstTenantId();
    const created = (await (
      await post(`${base}/tenant/${tenantId}/applications`, { name: 'App' })
    ).json()) as { id: string };

    const res = await fetch(
      `${base}/tenant/${tenantId}/applications/${created.id}`,
      {
        method: 'PATCH',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ description: '' }),
      },
    );

    expect(res.status).toBe(422);
  });

  it('returns 404 for an unknown tenant', async () => {
    const res = await fetch(
      `${base}/tenant/${crypto.randomUUID()}/applications`,
    );

    expect(res.status).toBe(404);
  });
});

describe('device handlers', () => {
  it('creates a device and lowercases the euis', async () => {
    const appId = await firstAppId();
    const res = await post(
      `${base}/devices`,
      validDevice(appId, 'AABBCCDDEEFF0001'),
    );
    const body = (await res.json()) as { dev_eui: string; id: string };

    expect(res.status).toBe(201);
    expect(body.id).toMatch(UUID_RE);
    expect(body.dev_eui).toBe('aabbccddeeff0001');
  });

  it('rejects an invalid DevEUI with 422', async () => {
    const appId = await firstAppId();
    const res = await post(`${base}/devices`, validDevice(appId, 'abc'));

    expect(res.status).toBe(422);
  });

  it('returns 409 on a duplicate DevEUI', async () => {
    const appId = await firstAppId();
    const payload = validDevice(appId, 'aabbccddeeff0002');
    await post(`${base}/devices`, payload);

    const res = await post(`${base}/devices`, payload);

    expect(res.status).toBe(409);
  });

  it('lists devices filtered by app_id', async () => {
    const appId = await firstAppId();
    await post(`${base}/devices`, validDevice(appId, 'aabbccddeeff0003'));

    const res = await fetch(`${base}/devices?app_id=${appId}`);
    const devices = (await res.json()) as { dev_eui: string }[];

    expect(res.status).toBe(200);
    expect(
      devices.some((device) => device.dev_eui === 'aabbccddeeff0003'),
    ).toBe(true);
  });
});

describe('device nickname handlers', () => {
  it('stores nickname on create and returns it', async () => {
    const appId = await firstAppId();
    const res = await post(`${base}/devices`, {
      ...validDevice(appId, 'aabbccddeeff1001'),
      nickname: 'Sensor A',
    });
    const body = (await res.json()) as { nickname: string | null };

    expect(body.nickname).toBe('Sensor A');
  });

  it('updates nickname via PATCH and returns the device', async () => {
    const appId = await firstAppId();
    const created = (await (
      await post(`${base}/devices`, validDevice(appId, 'aabbccddeeff1002'))
    ).json()) as { id: string };

    const res = await fetch(`${base}/devices/${created.id}`, {
      method: 'PATCH',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ nickname: 'Novo' }),
    });

    expect(res.status).toBe(200);
    expect((await res.json()).nickname).toBe('Novo');
  });

  it('returns 404 when patching an unknown device', async () => {
    const res = await fetch(`${base}/devices/${crypto.randomUUID()}`, {
      method: 'PATCH',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ nickname: 'x' }),
    });

    expect(res.status).toBe(404);
  });
});

describe('provisioning status handler', () => {
  it('progresses pending -> provisioning -> running per application', async () => {
    const tenantId = crypto.randomUUID();
    const appId = crypto.randomUUID();
    const readStatus = async () =>
      (
        (await (
          await fetch(`${base}/tenant/${tenantId}/applications/${appId}/status`)
        ).json()) as { status: string }
      ).status;

    expect(await readStatus()).toBe('pending');
    expect(await readStatus()).toBe('provisioning');
    expect(await readStatus()).toBe('running');
    expect(await readStatus()).toBe('running');
  });

  it('honors the localStorage status override', async () => {
    const tenantId = crypto.randomUUID();
    const appId = crypto.randomUUID();
    localStorage.setItem('linx:mock-provisioning-status', 'error');

    try {
      const res = await fetch(
        `${base}/tenant/${tenantId}/applications/${appId}/status`,
      );
      const body = (await res.json()) as { status: string };

      expect(body.status).toBe('error');
    } finally {
      localStorage.removeItem('linx:mock-provisioning-status');
    }
  });
});

describe('rule handlers', () => {
  it('persists a created rule in the listing', async () => {
    const sensorField = `temperatura-${crypto.randomUUID()}`;
    const created = await post(`${base}/rules`, {
      sensor_field: sensorField,
      operator: '>',
      threshold: 40,
      action_type: 'downlink',
    });
    const rule = (await created.json()) as { id: string };

    expect(created.status).toBe(201);
    expect(rule.id).toMatch(UUID_RE);

    const listed = (await (await fetch(`${base}/rules`)).json()) as {
      sensor_field: string;
    }[];

    expect(listed.some((item) => item.sensor_field === sensorField)).toBe(true);
  });

  it('rejects a rule with an invalid threshold with 422', async () => {
    const res = await post(`${base}/rules`, {
      sensor_field: 'temperatura',
      operator: '>',
      threshold: Number.NaN,
      action_type: 'downlink',
    });

    expect(res.status).toBe(422);
  });
});

describe('telemetry handlers', () => {
  it('returns a paginated history envelope for a dev_eui', async () => {
    const res = await fetch(
      `${base}/telemetry?dev_eui=aabbccddeeff0004&limit=5`,
    );
    const body = (await res.json()) as {
      items: {
        time: string;
        dev_eui: string;
        payload: Record<string, unknown>;
      }[];
      next_cursor: string | null;
    };

    expect(res.status).toBe(200);
    expect(body.items).toHaveLength(5);
    expect(body.items[0].dev_eui).toBe('aabbccddeeff0004');
    expect(typeof body.items[0].payload.temperature).toBe('number');
    expect(body.next_cursor).toContain('aabbccddeeff0004');
  });

  it('paginates older events with the before cursor without repeating', async () => {
    const first = (await (
      await fetch(`${base}/telemetry?dev_eui=aabbccddeeff0004&limit=5`)
    ).json()) as {
      items: { time: string }[];
      next_cursor: string;
    };
    const second = (await (
      await fetch(
        `${base}/telemetry?dev_eui=aabbccddeeff0004&limit=5&before=${encodeURIComponent(
          first.next_cursor,
        )}`,
      )
    ).json()) as {
      items: { time: string }[];
      next_cursor: string | null;
    };

    expect(second.items).toHaveLength(5);
    expect(Date.parse(second.items[0].time)).toBeLessThan(
      Date.parse(first.items[first.items.length - 1].time),
    );
  });

  it('rejects an invalid before cursor with 422', async () => {
    const res = await fetch(
      `${base}/telemetry?dev_eui=aabbccddeeff0004&before=not-a-cursor`,
    );

    expect(res.status).toBe(422);
  });

  it('rejects a missing dev_eui with 422', async () => {
    const res = await fetch(`${base}/telemetry`);

    expect(res.status).toBe(422);
  });
});

function decodeJwtPayload(token: string): {
  exp: number;
  permissions: string[];
} {
  const base64 = token.split('.')[1].replace(/-/g, '+').replace(/_/g, '/');
  const padded = base64.padEnd(Math.ceil(base64.length / 4) * 4, '=');
  return JSON.parse(atob(padded)) as { exp: number; permissions: string[] };
}

describe('auth handlers', () => {
  it('accepts POST /auth/login and returns a usable access token', async () => {
    const res = await post(`${base}/auth/login`, {
      email: 'demo@linx.local',
      password: 'demo',
    });
    const body = (await res.json()) as {
      access_token: string;
      token_type: string;
      expires_in: number;
    };

    expect(res.status).toBe(200);
    expect(body.token_type).toBe('bearer');
    expect(body.expires_in).toBe(3600);

    const payload = decodeJwtPayload(body.access_token);
    expect(payload.exp).toBeGreaterThan(Math.floor(Date.now() / 1000));
    expect(payload.permissions).toEqual(
      expect.arrayContaining([
        'user:read',
        'user:create',
        'user:update',
        'user:delete',
      ]),
    );
  });

  it('rejects POST /auth/refresh without the anti-CSRF header', async () => {
    const res = await fetch(`${base}/auth/refresh`, { method: 'POST' });

    expect(res.status).toBe(403);
    expect(await res.json()).toEqual({
      detail: 'Missing or invalid anti-CSRF header',
    });
  });

  it('accepts POST /auth/refresh with the header and sets a strict scoped cookie', async () => {
    const res = await fetch(`${base}/auth/refresh`, {
      method: 'POST',
      headers: { 'X-Requested-With': 'XMLHttpRequest' },
    });

    expect(res.status).toBe(200);
    const setCookie = res.headers.get('Set-Cookie') ?? '';
    expect(setCookie).toContain('SameSite=Strict');
    expect(setCookie).toContain('Path=/api/v1/auth');
  });

  it('rejects POST /auth/logout without the anti-CSRF header', async () => {
    const res = await fetch(`${base}/auth/logout`, { method: 'POST' });

    expect(res.status).toBe(403);
    expect(await res.json()).toEqual({
      detail: 'Missing or invalid anti-CSRF header',
    });
  });

  it('accepts POST /auth/logout with the header and clears the cookie', async () => {
    const res = await fetch(`${base}/auth/logout`, {
      method: 'POST',
      headers: { 'X-Requested-With': 'XMLHttpRequest' },
    });

    expect(res.status).toBe(204);
    const setCookie = res.headers.get('Set-Cookie') ?? '';
    expect(setCookie).toContain('refresh_token=');
    expect(setCookie).toContain('Max-Age=0');
    expect(setCookie).toContain('Path=/api/v1/auth');
  });

  it('rejects POST /auth/login without credentials', async () => {
    const res = await post(`${base}/auth/login`, {});

    expect(res.status).toBe(422);
  });

  it('issues a mock ws ticket for the telemetry socket', async () => {
    const res = await post(`${base}/auth/ws-ticket`, {
      app_id: 'app-demo',
    });
    const body = (await res.json()) as {
      ticket: string;
      expires_in: number;
    };

    expect(res.status).toBe(200);
    expect(body.ticket).toBe('mock-ticket');
    expect(body.expires_in).toBe(60);
  });
});

describe('user handlers', () => {
  it('serves GET /user with role and status', async () => {
    const res = await fetch(`${base}/user`);
    const users = (await res.json()) as {
      id: string;
      email: string;
      is_admin: boolean;
      is_active: boolean;
    }[];

    expect(res.status).toBe(200);
    expect(users.length).toBeGreaterThan(0);
    expect(users[0].id).toMatch(UUID_RE);
    expect(typeof users[0].is_admin).toBe('boolean');
    expect(typeof users[0].is_active).toBe('boolean');
  });

  it('updates role and status via PATCH /user/:user_id', async () => {
    const listRes = await fetch(`${base}/user`);
    const users = (await listRes.json()) as { id: string }[];
    const userId = users[0].id;

    const res = await fetch(`${base}/user/${userId}`, {
      method: 'PATCH',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ role: 'admin', is_active: false }),
    });
    const updated = (await res.json()) as {
      is_admin: boolean;
      is_active: boolean;
    };

    expect(res.status).toBe(200);
    expect(updated.is_admin).toBe(true);
    expect(updated.is_active).toBe(false);
  });

  it('generates an invite token via POST /tenant/:tenant_id/invite', async () => {
    const res = await post(`${base}/tenant/tenant-1/invite`, {
      email: 'new@example.com',
      role: 'member',
    });
    const body = (await res.json()) as { invite_token: string };

    expect(res.status).toBe(201);
    expect(body.invite_token).toBe('mock-invite-token');
  });
});

function fakeJwt(payload: Record<string, unknown>): string {
  const encode = (value: object) =>
    btoa(JSON.stringify(value))
      .replace(/\+/g, '-')
      .replace(/\//g, '_')
      .replace(/=+$/, '');
  return `${encode({ alg: 'none', typ: 'JWT' })}.${encode(payload)}.mock`;
}

describe('downlink handlers', () => {
  async function createDevice(devEui: string): Promise<void> {
    const appId = await firstAppId();
    const res = await post(`${base}/devices`, validDevice(appId, devEui));
    expect(res.status).toBe(201);
  }

  const payload = btoa('{"cmd":"on"}');

  it('accepts a valid downlink and returns 202 queued', async () => {
    await createDevice('aabbccddeeff0a01');

    const res = await post(`${base}/downlinks`, {
      dev_eui: 'aabbccddeeff0a01',
      payload,
      f_port: 10,
      confirmed: true,
    });

    expect(res.status).toBe(202);
    expect(await res.json()).toEqual({ status: 'queued' });
  });

  it('rejects payload that is not strict base64', async () => {
    await createDevice('aabbccddeeff0a02');

    const res = await post(`${base}/downlinks`, {
      dev_eui: 'aabbccddeeff0a02',
      payload: 'not-base64!',
    });

    expect(res.status).toBe(422);
  });

  it('rejects payloads above 242 bytes', async () => {
    await createDevice('aabbccddeeff0a03');

    const res = await post(`${base}/downlinks`, {
      dev_eui: 'aabbccddeeff0a03',
      payload: btoa('a'.repeat(243)),
    });

    expect(res.status).toBe(422);
    expect((await res.json()) as { detail: string }).toEqual({
      detail: 'payload must be at most 242 bytes',
    });
  });

  it('rejects f_port outside 1..223', async () => {
    await createDevice('aabbccddeeff0a04');

    const res = await post(`${base}/downlinks`, {
      dev_eui: 'aabbccddeeff0a04',
      payload,
      f_port: 224,
    });

    expect(res.status).toBe(422);
  });

  it('returns 404 for an unregistered device', async () => {
    const res = await post(`${base}/downlinks`, {
      dev_eui: 'ffffffffffffffff',
      payload,
    });

    expect(res.status).toBe(404);
  });

  it('returns 403 when the token lacks downlink:create', async () => {
    await createDevice('aabbccddeeff0a05');
    const token = fakeJwt({ sub: 'mock', permissions: ['device:read'] });

    const res = await fetch(`${base}/downlinks`, {
      method: 'POST',
      headers: {
        'Content-Type': 'application/json',
        Authorization: `Bearer ${token}`,
      },
      body: JSON.stringify({
        dev_eui: 'aabbccddeeff0a05',
        payload,
      }),
    });

    expect(res.status).toBe(403);
  });
});
