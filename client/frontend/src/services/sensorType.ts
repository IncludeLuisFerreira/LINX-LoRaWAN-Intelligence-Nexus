import { api } from './api';

export interface SensorTypeField {
  field_name: string;
  label: string | null;
  unit: string | null;
  chart_type: string;
  aggregation: string;
  min: number | null;
  max: number | null;
}

export interface SensorTypeOption {
  id: string;
  label: string;
  fields: SensorTypeField[];
}

export const sensorTypeService = {
  list: async (): Promise<SensorTypeOption[]> => {
    const response = await api.get<SensorTypeOption[]>('/sensor-types');
    return response.data;
  },
};
