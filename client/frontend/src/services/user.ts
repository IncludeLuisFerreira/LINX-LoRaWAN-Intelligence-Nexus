import { api } from './api';

export type UserRole = 'admin' | 'member';

export interface UserOutput {
  id: string;
  email: string;
  is_admin: boolean;
  is_active: boolean;
  email_verified: boolean;
  note: string;
  created_at: string;
  updated_at: string;
}

export interface TenantMemberOutput {
  tenant_id: string;
  user_id: string;
  email: string;
  is_admin: boolean;
  is_active: boolean;
  is_device_admin: boolean;
  is_gateway_admin: boolean;
  created_at: string;
  updated_at: string;
}

export interface TenantMemberUpdate {
  user_id: string;
  is_admin: boolean;
  is_device_admin: boolean;
  is_gateway_admin: boolean;
}

export interface InviteInput {
  email: string;
  role: UserRole;
}

export interface InviteOutput {
  invite_link?: string;
  link?: string;
  invite_token?: string;
  token?: string;
}

/** Monta o link exibido na UI a partir da resposta do convite. */
export function inviteLink(invite: InviteOutput): string {
  const link = invite.invite_link ?? invite.link;
  if (link) return link;

  const token = invite.invite_token ?? invite.token;
  return token ? `${window.location.origin}/invite/${token}` : '';
}

export const userService = {
  list: async (): Promise<UserOutput[]> => {
    const response = await api.get<UserOutput[]>('/user');
    return response.data;
  },

  listMembers: async (tenantId: string): Promise<TenantMemberOutput[]> => {
    const response = await api.get<TenantMemberOutput[]>(
      `/tenant/${tenantId}/members`,
    );
    return response.data;
  },

  upsertMember: async (
    tenantId: string,
    data: TenantMemberUpdate,
  ): Promise<TenantMemberOutput> => {
    const response = await api.post<TenantMemberOutput>(
      `/tenant/${tenantId}/members`,
      data,
    );
    return response.data;
  },

  removeMember: async (tenantId: string, userId: string): Promise<void> => {
    await api.delete(`/tenant/${tenantId}/members/${userId}`);
  },

  invite: async (
    tenantId: string,
    data: InviteInput,
  ): Promise<InviteOutput> => {
    const response = await api.post<InviteOutput>(
      `/tenant/${tenantId}/invite`,
      data,
    );
    return response.data;
  },

  updateRole: async (id: string, role: UserRole): Promise<UserOutput> => {
    const response = await api.patch<UserOutput>(`/user/${id}`, { role });
    return response.data;
  },

  deactivate: async (id: string): Promise<UserOutput> => {
    const response = await api.patch<UserOutput>(`/user/${id}`, {
      is_active: false,
    });
    return response.data;
  },
};
