import { api } from './api';

/** Mesmo teto do backend (`DownlinkCreate`): 242 bytes no payload decodificado. */
export const MAX_DOWNLINK_BYTES = 242;
export const MIN_F_PORT = 1;
export const MAX_F_PORT = 223;

export interface DownlinkCreateInput {
  dev_eui: string;
  /** JSON string (validated) que será enviado como payload base64 ao backend. */
  payload_json: string;
  f_port?: number;
  confirmed?: boolean;
  signal?: AbortSignal;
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

/** Tamanho em bytes UTF-8 do payload (mesma conta do backend). */
export function downlinkPayloadBytes(value: string): number {
  return new TextEncoder().encode(value.trim()).length;
}

/**
 * Valida e converte o texto do modal em um objeto JSON.
 *
 * O firmware alvo recebe comandos como objeto (`{"cmd":"on"}`); escalares,
 * arrays e `null` são recusados para manter o contrato previsível.
 */
export function parseDownlinkJson(value: string): Record<string, unknown> {
  const trimmed = value.trim();
  if (!trimmed) {
    throw new Error('Payload JSON é obrigatório.');
  }
  let parsed: unknown;
  try {
    parsed = JSON.parse(trimmed) as unknown;
  } catch {
    throw new Error('JSON inválido.');
  }
  if (parsed === null || typeof parsed !== 'object' || Array.isArray(parsed)) {
    throw new Error('O payload deve ser um objeto JSON.');
  }
  return parsed as Record<string, unknown>;
}

/** Validação completa antes do POST: objeto JSON e limite de 242 bytes. */
export function validateDownlinkPayload(
  value: string,
): Record<string, unknown> {
  const payload = parseDownlinkJson(value);
  const bytes = downlinkPayloadBytes(value);
  if (bytes > MAX_DOWNLINK_BYTES) {
    throw new Error(
      `Payload excede ${MAX_DOWNLINK_BYTES} bytes (${bytes} bytes).`,
    );
  }
  return payload;
}

function validateFPort(fPort: number | undefined): number {
  const port = fPort ?? MIN_F_PORT;
  if (!Number.isInteger(port) || port < MIN_F_PORT || port > MAX_F_PORT) {
    throw new Error(
      `FPort deve ser um inteiro entre ${MIN_F_PORT} e ${MAX_F_PORT}.`,
    );
  }
  return port;
}

export const downlinkService = {
  send: async (input: DownlinkCreateInput): Promise<DownlinkResponse> => {
    // Valida JSON/limite antes de enviar (critérios da issue e do backend).
    validateDownlinkPayload(input.payload_json);
    const fPort = validateFPort(input.f_port);

    const response = await api.post<DownlinkResponse>(
      '/downlinks',
      {
        dev_eui: input.dev_eui,
        payload: encodePayloadBase64(input.payload_json.trim()),
        f_port: fPort,
        confirmed: input.confirmed ?? false,
      },
      { signal: input.signal },
    );
    return response.data;
  },
};
