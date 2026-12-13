import { api } from './api';

/** Provedores southbound suportados (spec #376). */
export const NETWORK_PROVIDER_TYPES = [
  'chirpstack',
  'ttn',
  'everynet',
  'generic_ingest',
] as const;

export type NetworkProviderType = (typeof NETWORK_PROVIDER_TYPES)[number];

export interface NetworkConnection {
  id: string;
  tenant_id: string;
  app_id: string;
  name: string;
  provider_type: NetworkProviderType;
  status: string;
  is_default: boolean;
  created_at: string;
  /** Config vem do backend já mascarada (tokens como `***`). */
  config: Record<string, unknown>;
}

/** Resposta de criação/rotação: único momento em que o token é exposto. */
export interface NetworkConnectionWithToken extends NetworkConnection {
  ingest_token: string;
}

export interface CreateNetworkConnectionInput {
  name: string;
  provider_type: NetworkProviderType;
  config: Record<string, unknown>;
  is_default?: boolean;
}

function connectionsPath(tenantId: string, appId: string): string {
  return `/tenant/${tenantId}/applications/${appId}/network-connections`;
}

/**
 * Conexões southbound por aplicação. O `ingest_token` só existe nas respostas
 * de `create` e `rotateIngestToken`; o serviço não o persiste em storage.
 */
export const networkConnectionService = {
  list: async (
    tenantId: string,
    appId: string,
  ): Promise<NetworkConnection[]> => {
    const response = await api.get<NetworkConnection[]>(
      connectionsPath(tenantId, appId),
    );
    return response.data;
  },

  create: async (
    tenantId: string,
    appId: string,
    input: CreateNetworkConnectionInput,
  ): Promise<NetworkConnectionWithToken> => {
    const response = await api.post<NetworkConnectionWithToken>(
      connectionsPath(tenantId, appId),
      input,
    );
    return response.data;
  },

  remove: async (
    tenantId: string,
    appId: string,
    connectionId: string,
  ): Promise<void> => {
    await api.delete(
      `${connectionsPath(tenantId, appId)}/${connectionId}`,
    );
  },

  rotateIngestToken: async (
    tenantId: string,
    appId: string,
    connectionId: string,
  ): Promise<NetworkConnectionWithToken> => {
    const response = await api.post<NetworkConnectionWithToken>(
      `${connectionsPath(tenantId, appId)}/${connectionId}/rotate-ingest-token`,
    );
    return response.data;
  },
};
