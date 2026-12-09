import { api } from './api';

export interface AlertEvent {
  alert_id: string;
  rule_id: string;
  dev_eui: string;
  triggered_at: string;
  message: string;
}

interface AlertApiItem {
  id?: string;
  alert_id?: string;
  rule_id: string;
  dev_eui: string;
  triggered_at: string;
  message: string;
}

function normalize(item: AlertApiItem): AlertEvent {
  return {
    alert_id: item.alert_id ?? item.id ?? '',
    rule_id: item.rule_id,
    dev_eui: item.dev_eui,
    triggered_at: item.triggered_at,
    message: item.message,
  };
}

export function sortAlertsDesc(items: AlertEvent[]): AlertEvent[] {
  return [...items].sort(
    (a, b) => Date.parse(b.triggered_at) - Date.parse(a.triggered_at),
  );
}

export const alertService = {
  list: async (): Promise<AlertEvent[]> => {
    const response = await api.get<AlertApiItem[]>('/alerts');
    return sortAlertsDesc(response.data.map(normalize));
  },
};
