import { api } from './api';

export type NotificationChannel = 'email' | 'telegram';

export interface NotificationContact {
  id: string;
  channel: NotificationChannel;
  label: string | null;
  value: string;
}

export interface CreateNotificationContactInput {
  channel: NotificationChannel;
  label?: string | null;
  value: string;
}

export interface UpdateNotificationContactInput {
  label?: string | null;
  value?: string;
}

const basePath = (appId: string) =>
  `/applications/${appId}/notification-contacts`;

export const notificationContactService = {
  list: async (appId: string): Promise<NotificationContact[]> => {
    const response = await api.get<NotificationContact[]>(basePath(appId));
    return response.data;
  },

  create: async (
    appId: string,
    payload: CreateNotificationContactInput,
  ): Promise<NotificationContact> => {
    const response = await api.post<NotificationContact>(
      basePath(appId),
      payload,
    );
    return response.data;
  },

  update: async (
    appId: string,
    contactId: string,
    payload: UpdateNotificationContactInput,
  ): Promise<NotificationContact> => {
    const response = await api.patch<NotificationContact>(
      `${basePath(appId)}/${contactId}`,
      payload,
    );
    return response.data;
  },

  remove: async (appId: string, contactId: string): Promise<void> => {
    await api.delete(`${basePath(appId)}/${contactId}`);
  },
};
