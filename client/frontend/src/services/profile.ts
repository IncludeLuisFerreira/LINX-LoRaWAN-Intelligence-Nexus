import { api } from './api';

export interface Profile {
  id: string;
  email: string;
  is_admin: boolean;
  is_active: boolean;
  email_verified: boolean;
  note: string;
  created_at: string;
  updated_at: string;
}

export interface UpdateProfileInput {
  email?: string;
  password?: string;
  note?: string;
}

export const profileService = {
  get: async (): Promise<Profile> => {
    const response = await api.get<Profile>('/me');
    return response.data;
  },

  update: async (payload: UpdateProfileInput): Promise<Profile> => {
    const response = await api.patch<Profile>('/me', payload);
    return response.data;
  },
};
