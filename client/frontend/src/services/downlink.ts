import { api } from './api';

export interface DownlinkCreateInput {
  dev_eui: string;
  /** JSON string (validated) que será enviado como payload base64 ao backend. */
  payload_json: string;
  f_port?: number;
  confirmed?: boolean;
}

export interface DownlinkResponse {
  status: 'queued';
}

function encodePayloadBase64(jsonText: string): string {
  // Converte o JSON (texto UTF-8) para base64, formato esperado pelo backend.
  const bytes = new TextEncoder().encode(jsonText);
  let binary = '';
  for (const b of bytes) binary += String.fromCharCode(b);
  return btoa(binary);
}

export function parseDownlinkJson(value: string): unknown {
  const trimmed = value.trim();
  if (!trimmed) {
    throw new Error('Payload JSON é obrigatório.');
  }
  try {
    return JSON.parse(trimmed) as unknown;
  } catch {
    throw new Error('JSON inválido.');
  }
}

export const downlinkService = {
  send: async (input: DownlinkCreateInput): Promise<DownlinkResponse> => {
    // Valida JSON antes de enviar (critério da issue).
    parseDownlinkJson(input.payload_json);

    const response = await api.post<DownlinkResponse>('/downlinks', {
      dev_eui: input.dev_eui,
      payload: encodePayloadBase64(input.payload_json.trim()),
      f_port: input.f_port ?? 1,
      confirmed: input.confirmed ?? false,
    });
    return response.data;
  },
};
