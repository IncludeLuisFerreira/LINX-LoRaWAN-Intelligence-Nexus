import { api } from './api';
import { fetchAllPages } from './pagination';

export type BoardKind = 'thingsboard';

export interface BoardIntegrationConfig {
  base_url: string;
  mode?: string;
  events?: string[];
  send_radio?: boolean;
}

export interface BoardIntegration {
  id: string;
  application_id: string;
  kind: BoardKind;
  enabled: boolean;
  config: BoardIntegrationConfig;
  has_credentials: boolean;
  device_euis: string[];
  created_at: string;
  updated_at: string;
}

export interface BoardDelivery {
  id: number;
  integration_id: string;
  application_id: string;
  /** Pode ser uuid4 ou uuid5 (fallback idempotente do backend). */
  event_id: string;
  event_type: string;
  status: 'pending' | 'success' | 'failed' | 'dead';
  attempts: number;
  last_status_code: number | null;
  last_error: string | null;
  next_attempt_at: string | null;
  created_at: string;
  completed_at: string | null;
}

export interface DeviceTokens {
  device_tokens: Record<string, string>;
}

export interface CreateBoardIntegrationInput {
  kind: BoardKind;
  config: BoardIntegrationConfig;
  credentials: DeviceTokens;
  enabled?: boolean;
}

export interface UpdateBoardIntegrationInput {
  config?: BoardIntegrationConfig;
  credentials?: DeviceTokens;
  remove_device_euis?: string[];
  enabled?: boolean;
}

function boardPath(tenantId: string, appId: string): string {
  return `/tenant/${tenantId}/applications/${appId}/board-integrations`;
}

/**
 * Integrações de saída por aplicação. Tokens nunca são retornados pela API:
 * a UI só conhece `has_credentials` e `device_euis`.
 */
export const boardIntegrationService = {
  list: (
    tenantId: string,
    appId: string,
  ): Promise<BoardIntegration[]> =>
    fetchAllPages(async (skip, limit) => {
      const response = await api.get<BoardIntegration[]>(
        boardPath(tenantId, appId),
        { params: { skip, limit } },
      );
      return response.data;
    }),

  create: async (
    tenantId: string,
    appId: string,
    input: CreateBoardIntegrationInput,
  ): Promise<BoardIntegration> => {
    const response = await api.post<BoardIntegration>(
      boardPath(tenantId, appId),
      input,
    );
    return response.data;
  },

  patch: async (
    tenantId: string,
    appId: string,
    id: string,
    input: UpdateBoardIntegrationInput,
  ): Promise<BoardIntegration> => {
    const response = await api.patch<BoardIntegration>(
      `${boardPath(tenantId, appId)}/${id}`,
      input,
    );
    return response.data;
  },

  remove: async (
    tenantId: string,
    appId: string,
    id: string,
  ): Promise<void> => {
    await api.delete(`${boardPath(tenantId, appId)}/${id}`);
  },

  listDeliveries: async (
    tenantId: string,
    appId: string,
    id: string,
    limit = 20,
  ): Promise<BoardDelivery[]> => {
    const response = await api.get<BoardDelivery[]>(
      `${boardPath(tenantId, appId)}/${id}/deliveries`,
      { params: { limit } },
    );
    return response.data;
  },
};
