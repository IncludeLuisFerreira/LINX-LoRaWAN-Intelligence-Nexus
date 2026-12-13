import { api } from './api';
import { fetchAllPages } from './pagination';

export interface WebhookEndpoint {
  id: string;
  application_id: string;
  url: string;
  events: string[];
  enabled: boolean;
  created_at: string;
  updated_at: string;
}

/** Resposta de criação: único momento em que o segredo é exposto. */
export interface WebhookEndpointCreated extends WebhookEndpoint {
  secret: string;
}

export interface WebhookDelivery {
  id: number;
  webhook_id: string;
  application_id: string;
  event_id: string;
  event_type: string;
  status: string;
  attempts: number;
  last_status_code: number | null;
  last_error: string | null;
  next_attempt_at: string | null;
  created_at: string;
  completed_at: string | null;
}

export interface CreateWebhookInput {
  url: string;
  events: string[];
  enabled?: boolean;
}

export interface UpdateWebhookInput {
  url?: string;
  events?: string[];
  enabled?: boolean;
}

function webhooksPath(tenantId: string, appId: string): string {
  return `/tenant/${tenantId}/applications/${appId}/webhooks`;
}

/**
 * Configuração de webhooks por aplicação. O segredo só existe na resposta de
 * `create`; listagens e atualizações nunca o expõem.
 *
 * As rotas de configuração são as mesmas do contrato JWT da aplicação
 * (`/tenant/{tenant_id}/applications/{app_id}/webhooks`, spec §4.5).
 */
export const webhookService = {
  list: (
    tenantId: string,
    appId: string,
  ): Promise<WebhookEndpoint[]> =>
    fetchAllPages(async (skip, limit) => {
      const response = await api.get<WebhookEndpoint[]>(
        webhooksPath(tenantId, appId),
        { params: { skip, limit } },
      );
      return response.data;
    }),

  create: async (
    tenantId: string,
    appId: string,
    input: CreateWebhookInput,
  ): Promise<WebhookEndpointCreated> => {
    const response = await api.post<WebhookEndpointCreated>(
      webhooksPath(tenantId, appId),
      input,
    );
    return response.data;
  },

  patch: async (
    tenantId: string,
    appId: string,
    webhookId: string,
    input: UpdateWebhookInput,
  ): Promise<WebhookEndpoint> => {
    const response = await api.patch<WebhookEndpoint>(
      `${webhooksPath(tenantId, appId)}/${webhookId}`,
      input,
    );
    return response.data;
  },

  remove: async (
    tenantId: string,
    appId: string,
    webhookId: string,
  ): Promise<void> => {
    await api.delete(`${webhooksPath(tenantId, appId)}/${webhookId}`);
  },

  listDeliveries: (
    tenantId: string,
    appId: string,
    webhookId: string,
  ): Promise<WebhookDelivery[]> =>
    fetchAllPages(async (skip, limit) => {
      const response = await api.get<WebhookDelivery[]>(
        `${webhooksPath(tenantId, appId)}/${webhookId}/deliveries`,
        { params: { skip, limit } },
      );
      return response.data;
    }),
};
