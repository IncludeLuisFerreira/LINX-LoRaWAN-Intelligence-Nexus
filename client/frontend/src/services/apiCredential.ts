import { api } from './api';

/** Escopos permitidos para credenciais de API externa (spec §4.3). */
export const API_CREDENTIAL_SCOPES = [
  'apps:read',
  'devices:read',
  'devices:write',
  'alerts:read',
  'downlinks:write',
  'telemetry:read',
  'webhooks:read',
  'webhooks:write',
  'network:read',
  'network:write',
] as const;

export type ApiCredentialScope = (typeof API_CREDENTIAL_SCOPES)[number];

/**
 * Escopos marcados por padrão na UI. Escopos de escrita exigem seleção
 * explícita (spec §4.3): `devices:write`, `downlinks:write`, `webhooks:write`.
 */
export const DEFAULT_API_CREDENTIAL_SCOPES: readonly ApiCredentialScope[] = [
  'apps:read',
  'devices:read',
  'alerts:read',
  'telemetry:read',
];

export interface ApiCredential {
  id: string;
  name: string;
  key_prefix: string;
  scopes: string[];
  expires_at: string | null;
  revoked_at: string | null;
  last_used_at: string | null;
  created_at: string;
}

/** Resposta de criação/rotação: único momento em que a chave é exposta. */
export interface ApiCredentialWithKey extends ApiCredential {
  key: string;
}

export interface CreateApiCredentialInput {
  name: string;
  scopes: string[];
  expires_at?: string | null;
}

function credentialsPath(tenantId: string, appId: string): string {
  return `/tenant/${tenantId}/applications/${appId}/api-keys`;
}

/**
 * Credenciais de API por aplicação. A chave completa só existe nas respostas
 * de `create` e `rotate`; o serviço não a persiste em nenhum storage.
 */
export const apiCredentialService = {
  list: async (
    tenantId: string,
    appId: string,
  ): Promise<ApiCredential[]> => {
    const response = await api.get<ApiCredential[]>(
      credentialsPath(tenantId, appId),
    );
    return response.data;
  },

  create: async (
    tenantId: string,
    appId: string,
    input: CreateApiCredentialInput,
  ): Promise<ApiCredentialWithKey> => {
    const response = await api.post<ApiCredentialWithKey>(
      credentialsPath(tenantId, appId),
      input,
    );
    return response.data;
  },

  rotate: async (
    tenantId: string,
    appId: string,
    credentialId: string,
  ): Promise<ApiCredentialWithKey> => {
    const response = await api.post<ApiCredentialWithKey>(
      `${credentialsPath(tenantId, appId)}/${credentialId}/rotate`,
    );
    return response.data;
  },

  revoke: async (
    tenantId: string,
    appId: string,
    credentialId: string,
  ): Promise<void> => {
    await api.delete(`${credentialsPath(tenantId, appId)}/${credentialId}`);
  },
};
