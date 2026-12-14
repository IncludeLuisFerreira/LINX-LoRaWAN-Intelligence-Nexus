import { api } from './api';
import { fetchAllPages } from './pagination';

export type BoardKind = 'thingsboard';

export interface BoardIntegration {
  id: string;
  application_id: string;
  kind: BoardKind;
  enabled: boolean;
  config: Record<string, unknown>;
  created_at: string;
  updated_at: string;
}

export interface CreateBoardIntegrationInput {
  kind: BoardKind;
  enabled?: boolean;
}

export interface UpdateBoardIntegrationInput {
  enabled?: boolean;
}

function boardPath(tenantId: string, appId: string): string {
  return `/tenant/${tenantId}/applications/${appId}/board-integrations`;
}

/** Integrações de board por aplicação (shell do fluxo de leitura). */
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
};
