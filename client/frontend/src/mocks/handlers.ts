import { http, HttpResponse } from 'msw';
import type { ProvisioningStatusValue } from '../services/app';

interface MockTenant {
  id: string;
  name: string;
  description: string;
  created_at: string;
  updated_at: string;
}

interface MockApplication {
  id: string;
  name: string;
  description: string;
  created_at: string;
  updated_at: string;
}

const now = () => new Date().toISOString();

const tenantAlfaId = crypto.randomUUID();

const mockTenants: MockTenant[] = [
  {
    id: tenantAlfaId,
    name: 'Organização Alfa',
    description: '',
    created_at: now(),
    updated_at: now(),
  },
  {
    id: crypto.randomUUID(),
    name: 'Organização Beta',
    description: '',
    created_at: now(),
    updated_at: now(),
  },
];

const mockAppsByTenant: Record<string, MockApplication[]> = {
  [tenantAlfaId]: [
    {
      id: crypto.randomUUID(),
      name: 'App Sensores',
      description: '',
      created_at: now(),
      updated_at: now(),
    },
  ],
};

interface MockUser {
  id: string;
  email: string;
  is_admin: boolean;
  is_active: boolean;
  email_verified: boolean;
  note: string;
  created_at: string;
  updated_at: string;
}

const mockUsers: MockUser[] = [
  {
    id: crypto.randomUUID(),
    email: 'admin@linx.local',
    is_admin: true,
    is_active: true,
    email_verified: true,
    note: '',
    created_at: now(),
    updated_at: now(),
  },
  {
    id: crypto.randomUUID(),
    email: 'membro@linx.local',
    is_admin: false,
    is_active: true,
    email_verified: true,
    note: '',
    created_at: now(),
    updated_at: now(),
  },
];

/**
 * Simula a evolução do provisionamento no MSW. Sem override, cada consulta
 * avança pending -> provisioning -> running. Use a chave abaixo no
 * localStorage para forçar um estado específico, inclusive error.
 */
const MOCK_PROVISIONING_OVERRIDE_KEY = 'linx:mock-provisioning-status';
const MOCK_PROVISIONING_SEQUENCE: ProvisioningStatusValue[] = [
  'pending',
  'provisioning',
  'running',
];
const mockProvisioningStep: Record<string, number> = {};

function nextMockProvisioningStatus(appId: string): ProvisioningStatusValue {
  const override = globalThis.localStorage?.getItem(
    MOCK_PROVISIONING_OVERRIDE_KEY,
  );
  if (
    override === 'pending' ||
    override === 'provisioning' ||
    override === 'running' ||
    override === 'error'
  ) {
    return override;
  }

  const step = mockProvisioningStep[appId] ?? 0;
  mockProvisioningStep[appId] = step + 1;
  return MOCK_PROVISIONING_SEQUENCE[
    Math.min(step, MOCK_PROVISIONING_SEQUENCE.length - 1)
  ];
}

interface MockTelemetryField {
  field_name: string;
  label: string | null;
  unit: string | null;
  chart_type: string;
  aggregation: string;
  min_value: number | null;
  max_value: number | null;
  sort_order: number;
}

interface MockDevice {
  id: string;
  dev_eui: string;
  app_id: string;
  join_eui: string;
  device_profile_id: string;
  nickname: string | null;
  sensor_type: string | null;
  telemetry_fields: MockTelemetryField[];
  created_at: string;
  updated_at: string;
}

const mockDevices: MockDevice[] = [];

// Histórico sintético estável: a base é fixada no carregamento do módulo para
// que páginas sucessivas (`before`) não mudem de conteúdo entre requisições.
const MOCK_TELEMETRY_EVENTS = 400;
const MOCK_TELEMETRY_BASE = Date.now();

interface MockRule {
  id: string;
  sensor_field: string;
  operator: string;
  threshold: number;
  action_type: string;
}

const mockRules: MockRule[] = [];

interface MockNotificationContact {
  id: string;
  app_id: string;
  channel: 'email' | 'telegram';
  label: string | null;
  value: string;
}

const mockNotificationContacts: MockNotificationContact[] = [];

interface MockAlert {
  id: string;
  rule_id: string;
  dev_eui: string;
  triggered_at: string;
  message: string;
}

// Alertas de exemplo para demonstrar a tela (#87) enquanto o endpoint REST
// ainda não existe no control_api.
const mockAlerts: MockAlert[] = [
  {
    id: crypto.randomUUID(),
    rule_id: crypto.randomUUID(),
    dev_eui: '0011223344556677',
    triggered_at: new Date(Date.now() - 60_000).toISOString(),
    message: 'Temperatura acima de 40 °C',
  },
  {
    id: crypto.randomUUID(),
    rule_id: crypto.randomUUID(),
    dev_eui: '8899aabbccddeeff',
    triggered_at: new Date(Date.now() - 5 * 60_000).toISOString(),
    message: 'Umidade abaixo de 30%',
  },
];

const mockDeviceProfiles = [{ id: crypto.randomUUID(), name: 'Perfil Teste' }];

const mockSensorTypes = [
  {
    id: 'temperature',
    label: 'Temperatura',
    fields: [
      {
        field_name: 'temperature',
        label: 'Temperatura',
        unit: '°C',
        chart_type: 'gauge',
        aggregation: 'none',
        min: -20,
        max: 60,
      },
      {
        field_name: 'battery',
        label: 'Bateria',
        unit: '%',
        chart_type: 'number',
        aggregation: 'none',
        min: 0,
        max: 100,
      },
    ],
  },
  {
    id: 'humidity',
    label: 'Umidade',
    fields: [
      {
        field_name: 'humidity',
        label: 'Umidade',
        unit: '%',
        chart_type: 'gauge',
        aggregation: 'none',
        min: 0,
        max: 100,
      },
    ],
  },
  {
    id: 'weather',
    label: 'Estação meteorológica',
    fields: [
      {
        field_name: 'temperature',
        label: 'Temperatura',
        unit: '°C',
        chart_type: 'gauge',
        aggregation: 'none',
        min: -20,
        max: 60,
      },
      {
        field_name: 'pressure',
        label: 'Pressão',
        unit: 'hPa',
        chart_type: 'number',
        aggregation: 'none',
        min: null,
        max: null,
      },
    ],
  },
  { id: 'generic', label: 'Genérico', fields: [] },
];

// Espelha `expand_telemetry_fields` do control_api: o preset `sensor_type`
// vira linhas de `telemetry_fields` com a ordem declarada no catálogo.
function expandMockTelemetryFields(
  sensorType: string,
): MockTelemetryField[] | null {
  const template = mockSensorTypes.find((item) => item.id === sensorType);
  if (!template) return null;
  return template.fields.map((field, index) => ({
    field_name: field.field_name,
    label: field.label,
    unit: field.unit,
    chart_type: field.chart_type,
    aggregation: field.aggregation,
    min_value: field.min,
    max_value: field.max,
    sort_order: index,
  }));
}

function findTenant(tenantId: string): MockTenant | undefined {
  return mockTenants.find((tenant) => tenant.id === tenantId);
}

function findAnyApplication(
  applicationId: string,
): MockApplication | undefined {
  return Object.values(mockAppsByTenant)
    .flat()
    .find((app) => app.id === applicationId);
}

const HEX16 = /^[0-9a-fA-F]{16}$/;
const HEX32 = /^[0-9a-fA-F]{32}$/;

function findApp(
  tenantId: string,
  applicationId: string,
): MockApplication | undefined {
  return (mockAppsByTenant[tenantId] ?? []).find(
    (app) => app.id === applicationId,
  );
}

function tenantNotFound() {
  return HttpResponse.json({ detail: 'Tenant not found!' }, { status: 404 });
}

function applicationNotFound() {
  return HttpResponse.json(
    { detail: 'Application not found!' },
    { status: 404 },
  );
}

function validationError(detail: string) {
  return HttpResponse.json({ detail }, { status: 422 });
}

function createdLocation(request: Request, path: string) {
  return `${new URL(request.url).origin}${path}`;
}

const MAX_DOWNLINK_BYTES = 242;

/** Base64 padrão, com padding (o backend usa `validate=True`). */
function decodeBase64(value: string): Uint8Array | null {
  if (!/^[A-Za-z0-9+/]+={0,2}$/.test(value) || value.length % 4 !== 0) {
    return null;
  }
  try {
    return Uint8Array.from(atob(value), (char) => char.charCodeAt(0));
  } catch {
    return null;
  }
}

/**
 * Lê as permissões do JWT sintético, quando a requisição traz Authorization.
 * Sem header (chamadas de teste diretas) a checagem é ignorada.
 */
function tokenPermissions(request: Request): string[] | null {
  const header = request.headers.get('Authorization') ?? '';
  if (!header.startsWith('Bearer ')) return null;
  const segment = header.slice('Bearer '.length).split('.')[1];
  if (!segment) return null;
  const padded = segment
    .replace(/-/g, '+')
    .replace(/_/g, '/')
    .padEnd(Math.ceil(segment.length / 4) * 4, '=');
  try {
    const payload = JSON.parse(atob(padded)) as { permissions?: unknown };
    return Array.isArray(payload.permissions)
      ? payload.permissions.filter(
          (permission): permission is string => typeof permission === 'string',
        )
      : [];
  } catch {
    return null;
  }
}

/**
 * Gera um JWT sintético (sem assinatura real) para a demo com
 * `VITE_ENABLE_MOCKS=true`. Inclui `exp` futuro para não ser tratado como
 * expirado pelo AuthGuard e permissões para o RBAC da UI.
 */
function mockAccessToken(): string {
  const encode = (value: object) =>
    btoa(JSON.stringify(value))
      .replace(/\+/g, '-')
      .replace(/\//g, '_')
      .replace(/=+$/, '');

  const header = encode({ alg: 'none', typ: 'JWT' });
  const payload = encode({
    sub: 'mock-user',
    email: 'demo@linx.local',
    type: 'access',
    permissions: [
      'tenant:read',
      'application:read',
      'device:read',
      'device:create',
      'downlink:create',
      'telemetry:read',
      'user:read',
      'user:create',
      'user:update',
      'user:delete',
    ],
    exp: Math.floor(Date.now() / 1000) + 60 * 60,
  });

  return `${header}.${payload}.mock-signature`;
}

export const handlers = [
  // --- AUTH ---
  // O fluxo principal (Auth0 Hosted UI + PKCE) NÃO é mockado: o browser é
  // redirecionado para o tenant real. Para uma demo offline use
  // VITE_ENABLE_MOCKS=true + VITE_AUTH_FAKE=true (Login.tsx cria um token
  // sintético em memória). O handler /auth/login abaixo mantém compatibilidade
  // com chamadas legadas de credenciais locais.
  // Aceita qualquer credencial não vazia para permitir a demo local sem
  // backend (`VITE_ENABLE_MOCKS=true`).
  http.post('*/api/v1/auth/login', async ({ request }) => {
    const body = (await request.json()) as {
      email?: string;
      password?: string;
    };

    if (!body.email || !body.password) {
      return validationError('email and password are required');
    }

    return HttpResponse.json(
      {
        access_token: mockAccessToken(),
        token_type: 'bearer',
        expires_in: 3600,
      },
      {
        headers: {
          // Mock roda em http://localhost: sem `Secure` (o browser
          // descartaria o cookie). SameSite=Strict espelha o backend em prod.
          'Set-Cookie':
            'refresh_token=mock-refresh-token; HttpOnly; Path=/api/v1/auth; SameSite=Strict',
        },
      },
    );
  }),

  http.post('*/api/v1/auth/refresh', ({ request }) => {
    // Espelha o anti-CSRF do backend (#297): sem o header customizado, 403.
    if (request.headers.get('X-Requested-With') !== 'XMLHttpRequest') {
      return HttpResponse.json(
        { detail: 'Missing or invalid anti-CSRF header' },
        { status: 403 },
      );
    }
    return HttpResponse.json(
      {
        access_token: mockAccessToken(),
        token_type: 'bearer',
        expires_in: 3600,
      },
      {
        headers: {
          'Set-Cookie':
            'refresh_token=mock-refresh-token; HttpOnly; Path=/api/v1/auth; SameSite=Strict',
        },
      },
    );
  }),

  http.post('*/api/v1/auth/logout', ({ request }) => {
    // Espelha o anti-CSRF do backend (#296): sem o header customizado, 403.
    if (request.headers.get('X-Requested-With') !== 'XMLHttpRequest') {
      return HttpResponse.json(
        { detail: 'Missing or invalid anti-CSRF header' },
        { status: 403 },
      );
    }
    return new HttpResponse(null, {
      status: 204,
      headers: {
        'Set-Cookie':
          'refresh_token=; HttpOnly; Path=/api/v1/auth; Max-Age=0; SameSite=Strict',
      },
    });
  }),

  http.post('*/api/v1/auth/ws-ticket', async ({ request }) => {
    const body = (await request.json()) as { app_id?: string };

    if (!body.app_id) {
      return validationError('app_id is required');
    }

    return HttpResponse.json({ ticket: 'mock-ticket', expires_in: 60 });
  }),

  // --- TENANTS ---
  http.get('*/api/v1/tenant', () => {
    return HttpResponse.json(mockTenants);
  }),

  http.post('*/api/v1/tenant', async ({ request }) => {
    const body = (await request.json()) as {
      name: string;
      description?: string;
    };
    const newTenant: MockTenant = {
      id: crypto.randomUUID(),
      name: body.name,
      description: body.description ?? '',
      created_at: now(),
      updated_at: now(),
    };
    mockTenants.push(newTenant);
    return HttpResponse.json(newTenant, {
      status: 201,
      headers: {
        Location: createdLocation(request, `/api/v1/tenant/${newTenant.id}`),
      },
    });
  }),

  http.get('*/api/v1/tenant/:tenant_id', ({ params }) => {
    const tenant = findTenant(String(params.tenant_id));
    if (!tenant) return tenantNotFound();
    return HttpResponse.json(tenant);
  }),

  http.patch('*/api/v1/tenant/:tenant_id', async ({ params, request }) => {
    const tenant = findTenant(String(params.tenant_id));
    if (!tenant) return tenantNotFound();

    const body = (await request.json()) as {
      name?: string;
      description?: string;
    };
    if (body.description !== undefined && body.description.length === 0) {
      return validationError('description must not be empty');
    }
    if (body.name !== undefined) tenant.name = body.name;
    if (body.description !== undefined) tenant.description = body.description;
    tenant.updated_at = now();
    return HttpResponse.json(tenant);
  }),

  http.delete('*/api/v1/tenant/:tenant_id', ({ params }) => {
    const id = String(params.tenant_id);
    const index = mockTenants.findIndex((t) => t.id === id);
    if (index === -1) return tenantNotFound();
    mockTenants.splice(index, 1);
    delete mockAppsByTenant[id];
    return new HttpResponse(null, { status: 204 });
  }),

  // --- APPLICATIONS (tenant-scoped) ---
  http.get('*/api/v1/tenant/:tenant_id/applications', ({ params }) => {
    const tenant = findTenant(String(params.tenant_id));
    if (!tenant) return tenantNotFound();
    return HttpResponse.json(mockAppsByTenant[tenant.id] ?? []);
  }),

  http.post(
    '*/api/v1/tenant/:tenant_id/applications',
    async ({ params, request }) => {
      const tenant = findTenant(String(params.tenant_id));
      if (!tenant) return tenantNotFound();

      const body = (await request.json()) as {
        name: string;
        description?: string;
      };
      const newApp: MockApplication = {
        id: crypto.randomUUID(),
        name: body.name,
        description: body.description ?? '',
        created_at: now(),
        updated_at: now(),
      };
      const apps = mockAppsByTenant[tenant.id] ?? [];
      apps.push(newApp);
      mockAppsByTenant[tenant.id] = apps;
      return HttpResponse.json(newApp, {
        status: 201,
        headers: {
          Location: createdLocation(
            request,
            `/api/v1/tenant/${tenant.id}/applications/${newApp.id}`,
          ),
        },
      });
    },
  ),

  http.get(
    '*/api/v1/tenant/:tenant_id/applications/:application_id',
    ({ params }) => {
      const tenant = findTenant(String(params.tenant_id));
      if (!tenant) return tenantNotFound();
      const app = findApp(tenant.id, String(params.application_id));
      if (!app) return applicationNotFound();
      return HttpResponse.json(app);
    },
  ),

  http.patch(
    '*/api/v1/tenant/:tenant_id/applications/:application_id',
    async ({ params, request }) => {
      const tenant = findTenant(String(params.tenant_id));
      if (!tenant) return tenantNotFound();
      const app = findApp(tenant.id, String(params.application_id));
      if (!app) return applicationNotFound();
      const body = (await request.json()) as {
        name?: string;
        description?: string;
      };
      if (body.description !== undefined && body.description.length === 0) {
        return validationError('description must not be empty');
      }
      if (body.name !== undefined) app.name = body.name;
      if (body.description !== undefined) app.description = body.description;
      app.updated_at = now();
      return HttpResponse.json(app);
    },
  ),

  http.delete(
    '*/api/v1/tenant/:tenant_id/applications/:application_id',
    ({ params }) => {
      const tenant = findTenant(String(params.tenant_id));
      if (!tenant) return tenantNotFound();
      const apps = mockAppsByTenant[tenant.id] ?? [];
      const index = apps.findIndex(
        (a) => a.id === String(params.application_id),
      );
      if (index === -1) return applicationNotFound();
      apps.splice(index, 1);
      return new HttpResponse(null, { status: 204 });
    },
  ),

  http.get(
    '*/api/v1/tenant/:tenant_id/applications/:application_id/status',
    ({ params }) => {
      const appId = String(params.application_id);
      return HttpResponse.json({
        app_id: appId,
        status: nextMockProvisioningStatus(appId),
        container_id: `mock-container-${appId}`,
      });
    },
  ),

  // --- DEVICE PROFILES ---
  http.get('*/api/v1/device-profile/', ({ request }) => {
    const appId = new URL(request.url).searchParams.get('app_id');
    if (!appId) return validationError('app_id is required');
    return HttpResponse.json(mockDeviceProfiles);
  }),

  // --- SENSOR TYPES (#409) ---
  http.get('*/api/v1/sensor-types', () => {
    return HttpResponse.json(mockSensorTypes);
  }),

  // --- DEVICES ---
  http.get('*/api/v1/devices', ({ request }) => {
    const appId = new URL(request.url).searchParams.get('app_id');
    if (!appId) return validationError('app_id is required');
    return HttpResponse.json(
      mockDevices.filter((device) => device.app_id === appId),
    );
  }),

  // --- Downlinks (UC07) ---
  http.post('*/api/v1/downlinks', async ({ request }) => {
    const permissions = tokenPermissions(request);
    if (permissions && !permissions.includes('downlink:create')) {
      return HttpResponse.json(
        { detail: 'Missing permission: downlink:create' },
        { status: 403 },
      );
    }

    const body = (await request.json()) as {
      dev_eui?: unknown;
      payload?: unknown;
      f_port?: unknown;
      confirmed?: unknown;
    };

    if (typeof body.dev_eui !== 'string' || !HEX16.test(body.dev_eui)) {
      return validationError('dev_eui must be 16 hex chars');
    }
    if (typeof body.payload !== 'string') {
      return validationError('payload must be valid base64');
    }
    const decoded = decodeBase64(body.payload);
    if (decoded === null) {
      return validationError('payload must be valid base64');
    }
    if (decoded.length === 0) {
      return validationError('payload must not be empty');
    }
    if (decoded.length > MAX_DOWNLINK_BYTES) {
      return validationError(
        `payload must be at most ${MAX_DOWNLINK_BYTES} bytes`,
      );
    }

    const fPort = body.f_port ?? 1;
    if (
      typeof fPort !== 'number' ||
      !Number.isInteger(fPort) ||
      fPort < 1 ||
      fPort > 223
    ) {
      return validationError('f_port must be between 1 and 223');
    }
    if (body.confirmed !== undefined && typeof body.confirmed !== 'boolean') {
      return validationError('confirmed must be boolean');
    }

    const devEui = body.dev_eui.toLowerCase();
    const device = mockDevices.find((item) => item.dev_eui === devEui);
    if (!device) {
      return HttpResponse.json(
        { detail: 'Device not found!' },
        { status: 404 },
      );
    }

    return HttpResponse.json({ status: 'queued' }, { status: 202 });
  }),

  http.post('*/api/v1/devices', async ({ request }) => {
    const body = (await request.json()) as {
      dev_eui: string;
      app_id: string;
      join_eui: string;
      app_key: string;
      device_profile_id: string;
      nickname?: string | null;
      sensor_type?: string | null;
      telemetry_fields?: MockTelemetryField[];
    };

    if (
      !HEX16.test(body.dev_eui) ||
      !HEX16.test(body.join_eui) ||
      !HEX32.test(body.app_key)
    ) {
      return validationError('invalid device keys');
    }
    if (!findAnyApplication(body.app_id)) return applicationNotFound();
    if (mockDevices.some((device) => device.dev_eui === body.dev_eui)) {
      return HttpResponse.json(
        { detail: 'Device already exists!' },
        { status: 409 },
      );
    }

    const expandedFields = body.sensor_type
      ? expandMockTelemetryFields(body.sensor_type)
      : null;
    if (body.sensor_type && expandedFields === null) {
      return HttpResponse.json(
        { detail: 'Unknown sensor_type' },
        { status: 400 },
      );
    }

    const newDevice: MockDevice = {
      id: crypto.randomUUID(),
      dev_eui: body.dev_eui.toLowerCase(),
      app_id: body.app_id,
      join_eui: body.join_eui.toLowerCase(),
      device_profile_id: body.device_profile_id,
      nickname: body.nickname?.trim() ? body.nickname.trim() : null,
      sensor_type: body.sensor_type ?? null,
      telemetry_fields: body.sensor_type
        ? (expandedFields ?? [])
        : (body.telemetry_fields ?? []),
      created_at: now(),
      updated_at: now(),
    };
    mockDevices.push(newDevice);
    return HttpResponse.json(newDevice, { status: 201 });
  }),

  http.delete('*/api/v1/devices/:device_id', ({ params }) => {
    const index = mockDevices.findIndex(
      (device) => device.id === String(params.device_id),
    );
    if (index === -1) {
      return HttpResponse.json(
        { detail: 'Device not found!' },
        { status: 404 },
      );
    }
    mockDevices.splice(index, 1);
    return new HttpResponse(null, { status: 204 });
  }),

  http.patch('*/api/v1/devices/:device_id', async ({ params, request }) => {
    const index = mockDevices.findIndex(
      (device) => device.id === String(params.device_id),
    );
    if (index === -1) {
      return HttpResponse.json(
        { detail: 'Device not found!' },
        { status: 404 },
      );
    }
    const body = (await request.json()) as { nickname?: string | null };
    if ('nickname' in body) {
      mockDevices[index].nickname = body.nickname?.trim()
        ? body.nickname.trim()
        : null;
    }
    mockDevices[index].updated_at = now();
    return HttpResponse.json(mockDevices[index]);
  }),

  // --- RULES (#86) ---
  // Espelha o contrato REST de regras. O GET lista no escopo do tenant e o
  // POST exige `application_id`, como no backend.
  http.get('*/api/v1/rules', () => {
    return HttpResponse.json(mockRules);
  }),

  http.post('*/api/v1/rules', async ({ request }) => {
    const payload = (await request.json()) as Omit<MockRule, 'id'>;
    if (
      !payload?.sensor_field?.trim() ||
      !payload.operator ||
      !Number.isFinite(payload.threshold) ||
      !payload.action_type
    ) {
      return validationError('Regra inválida');
    }
    const rule: MockRule = {
      ...payload,
      sensor_field: payload.sensor_field.trim(),
      id: crypto.randomUUID(),
    };
    mockRules.push(rule);
    return HttpResponse.json(rule, { status: 201 });
  }),

  http.patch('*/api/v1/rules/:rule_id', async ({ params, request }) => {
    const index = mockRules.findIndex(
      (rule) => rule.id === String(params.rule_id),
    );
    if (index === -1) return new HttpResponse(null, { status: 404 });

    const body = (await request.json()) as Partial<MockRule>;
    if (body.threshold !== undefined && !Number.isFinite(body.threshold)) {
      return validationError('Regra inválida');
    }
    const updated: MockRule = { ...mockRules[index], ...body };
    if (typeof updated.sensor_field === 'string') {
      updated.sensor_field = updated.sensor_field.trim();
    }
    mockRules[index] = updated;
    return HttpResponse.json(updated);
  }),

  http.delete('*/api/v1/rules/:rule_id', ({ params }) => {
    const index = mockRules.findIndex(
      (rule) => rule.id === String(params.rule_id),
    );
    if (index === -1) return new HttpResponse(null, { status: 404 });
    mockRules.splice(index, 1);
    return new HttpResponse(null, { status: 204 });
  }),

  // --- NOTIFICATION CONTACTS ---
  http.get(
    '*/api/v1/applications/:app_id/notification-contacts',
    ({ params }) =>
      HttpResponse.json(
        mockNotificationContacts.filter(
          (contact) => contact.app_id === String(params.app_id),
        ),
      ),
  ),

  http.post(
    '*/api/v1/applications/:app_id/notification-contacts',
    async ({ params, request }) => {
      const body = (await request.json()) as {
        channel?: 'email' | 'telegram';
        label?: string | null;
        value?: string;
      };
      if (!body.channel || !body.value?.trim()) {
        return validationError('Contato inválido');
      }
      const contact: MockNotificationContact = {
        id: crypto.randomUUID(),
        app_id: String(params.app_id),
        channel: body.channel,
        label: body.label ?? null,
        value: body.value.trim(),
      };
      mockNotificationContacts.push(contact);
      return HttpResponse.json(contact, { status: 201 });
    },
  ),

  http.patch(
    '*/api/v1/applications/:app_id/notification-contacts/:contact_id',
    async ({ params, request }) => {
      const contact = mockNotificationContacts.find(
        (item) =>
          item.id === String(params.contact_id) &&
          item.app_id === String(params.app_id),
      );
      if (!contact) return new HttpResponse(null, { status: 404 });
      const body = (await request.json()) as {
        label?: string | null;
        value?: string;
      };
      if (body.value !== undefined) contact.value = body.value.trim();
      if (body.label !== undefined) contact.label = body.label;
      return HttpResponse.json(contact);
    },
  ),

  http.delete(
    '*/api/v1/applications/:app_id/notification-contacts/:contact_id',
    ({ params }) => {
      const index = mockNotificationContacts.findIndex(
        (item) =>
          item.id === String(params.contact_id) &&
          item.app_id === String(params.app_id),
      );
      if (index === -1) return new HttpResponse(null, { status: 404 });
      mockNotificationContacts.splice(index, 1);
      return new HttpResponse(null, { status: 204 });
    },
  ),

  // --- ME (perfil do usuário autenticado) ---
  http.get('*/api/v1/me', () => HttpResponse.json(mockUsers[0])),

  http.patch('*/api/v1/me', async ({ request }) => {
    const body = (await request.json()) as {
      email?: string;
      note?: string;
    };
    if (body.email !== undefined) mockUsers[0].email = body.email;
    if (body.note !== undefined) mockUsers[0].note = body.note;
    mockUsers[0].updated_at = now();
    return HttpResponse.json(mockUsers[0]);
  }),

  // --- ALERTS (#87) ---
  // Contrato previsto: GET /alerts paginado por skip/limit, com cursor
  // incremental `since` e escopo ao tenant do JWT no backend. Enquanto a rota
  // não existe no control_api, o MSW permite demonstrar e testar a tela.
  http.get('*/api/v1/alerts', ({ request }) => {
    const params = new URL(request.url).searchParams;
    const requestedSkip = Number(params.get('skip') ?? '0');
    const requestedLimit = Number(params.get('limit') ?? '100');
    const skip = Number.isFinite(requestedSkip)
      ? Math.max(0, requestedSkip)
      : 0;
    const limit = Number.isFinite(requestedLimit)
      ? Math.min(Math.max(1, requestedLimit), 100)
      : 100;
    const since = params.get('since');
    const sinceTime = since ? Date.parse(since) : Number.NaN;

    if (since && Number.isNaN(sinceTime)) {
      return validationError('since must be a valid ISO 8601 date-time');
    }

    const filtered = since
      ? mockAlerts.filter(
          (alert) => Date.parse(alert.triggered_at) >= sinceTime,
        )
      : mockAlerts;

    const sorted = [...filtered].sort((a, b) =>
      since
        ? Date.parse(a.triggered_at) - Date.parse(b.triggered_at)
        : Date.parse(b.triggered_at) - Date.parse(a.triggered_at),
    );
    return HttpResponse.json(sorted.slice(skip, skip + limit));
  }),

  // --- TELEMETRY ---
  // Histórico sintético de 400 eventos (1/min) com paginação real por `before`,
  // para que a tela consiga varrer períodos sem repetir a mesma página.
  http.get('*/api/v1/telemetry', ({ request }) => {
    const params = new URL(request.url).searchParams;
    const devEui = params.get('dev_eui');
    if (!devEui) return validationError('dev_eui is required');

    const requested = Number(params.get('limit') ?? '100');
    const limit = Number.isFinite(requested)
      ? Math.min(Math.max(1, requested), 200)
      : 100;

    let items = Array.from({ length: MOCK_TELEMETRY_EVENTS }, (_, index) => ({
      time: new Date(MOCK_TELEMETRY_BASE - index * 60000).toISOString(),
      dev_eui: devEui,
      payload: {
        temperature: 20 + (index % 8),
        humidity: 45 + (index % 12),
      },
      rssi: -70 - (index % 5),
      snr: 6 + (index % 4) / 2,
      app_id: 'mock-app',
      event_type: 'up',
    }));

    const before = params.get('before');
    if (before) {
      // Cursor composto `{time}|{dev_eui}|{event_type}` ou timestamp ISO puro.
      const cutoffMs = Date.parse(before.split('|')[0]);
      if (Number.isNaN(cutoffMs)) {
        return validationError('before must be a valid ISO 8601 date-time');
      }
      items = items.filter((item) => Date.parse(item.time) < cutoffMs);
    }

    const page = items.slice(0, limit);
    const last = page[page.length - 1];
    const hasMore = items.length > limit;
    return HttpResponse.json({
      items: page,
      next_cursor:
        hasMore && last ? `${last.time}|${devEui}|${last.event_type}` : null,
    });
  }),

  // --- USERS ---
  http.get('*/api/v1/user', () => HttpResponse.json(mockUsers)),

  http.patch('*/api/v1/user/:user_id', async ({ params, request }) => {
    const user = mockUsers.find((item) => item.id === String(params.user_id));
    if (!user) {
      return HttpResponse.json({ detail: 'User not found!' }, { status: 404 });
    }
    const body = (await request.json()) as {
      role?: 'admin' | 'member';
      is_active?: boolean;
    };
    if (body.role !== undefined) {
      user.is_admin = body.role === 'admin';
    }
    if (typeof body.is_active === 'boolean') {
      user.is_active = body.is_active;
    }
    user.updated_at = now();
    return HttpResponse.json(user);
  }),

  // Contrato previsto na issue #80 (backend de convites ainda em andamento).
  http.post('*/api/v1/tenant/:tenant_id/invite', async ({ request }) => {
    const body = (await request.json()) as { email?: string; role?: string };
    if (!body.email || !body.role) {
      return validationError('email and role are required');
    }
    return HttpResponse.json(
      {
        invite_token: 'mock-invite-token',
        invite_link: `https://linx.local/invite/mock-invite-token`,
      },
      { status: 201 },
    );
  }),
];
