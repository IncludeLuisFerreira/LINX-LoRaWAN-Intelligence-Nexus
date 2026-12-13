import { api } from './api';
import type { NotificationContact } from './notificationContact';

export const RULE_OPERATORS = ['>', '<', '==', '!='] as const;
export const RULE_ACTION_TYPES = ['downlink', 'telegram', 'email'] as const;

export type RuleOperator = (typeof RULE_OPERATORS)[number];
export type RuleActionType = (typeof RULE_ACTION_TYPES)[number];

export interface Rule {
  id: string;
  application_id: string;
  sensor_field: string;
  operator: RuleOperator;
  threshold: number;
  action_type: RuleActionType;
  notification_contacts: NotificationContact[];
}

export interface CreateRuleInput {
  application_id: string;
  sensor_field: string;
  operator: RuleOperator;
  threshold: number;
  action_type: RuleActionType;
  notification_contact_ids?: string[];
}

export interface UpdateRuleInput {
  sensor_field?: string;
  operator?: RuleOperator;
  threshold?: number;
  action_type?: RuleActionType;
  notification_contact_ids?: string[];
}

export const ruleService = {
  list: async (): Promise<Rule[]> => {
    const response = await api.get<Rule[]>('/rules');
    return response.data;
  },

  create: async (payload: CreateRuleInput): Promise<Rule> => {
    const response = await api.post<Rule>('/rules', payload);
    return response.data;
  },

  update: async (id: string, payload: UpdateRuleInput): Promise<Rule> => {
    const response = await api.patch<Rule>(`/rules/${id}`, payload);
    return response.data;
  },

  remove: async (id: string): Promise<void> => {
    await api.delete(`/rules/${id}`);
  },
};
