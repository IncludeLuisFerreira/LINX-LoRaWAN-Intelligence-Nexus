import { useEffect, useRef, useState } from 'react';
import {
  buildTelemetrySocketUrl,
  fetchWsTicket,
  parseTelemetryMessage,
  type TelemetryItem,
} from '../services/telemetry';

export type TelemetrySocketStatus = 'connecting' | 'online' | 'offline';

/** Tempo máximo parado em `connecting` antes de cair para `offline`. */
export const SOCKET_CONNECT_TIMEOUT_MS = 5000;

/**
 * Sequência de backoff de reconexão da issue #100: 1s, 2s, 4s, 8s e 30s.
 * Após o último item, toda tentativa continua esperando 30s.
 */
export const SOCKET_RECONNECT_DELAYS_MS = [
  1000, 2000, 4000, 8000, 30000,
] as const;

/** Base do backoff de reconexão (primeiro item da sequência). */
export const SOCKET_RECONNECT_BASE_MS = SOCKET_RECONNECT_DELAYS_MS[0];

/** Teto do backoff de reconexão. */
export const SOCKET_RECONNECT_MAX_MS =
  SOCKET_RECONNECT_DELAYS_MS[SOCKET_RECONNECT_DELAYS_MS.length - 1];

/**
 * Tempo mínimo com o socket aberto para a conexão ser considerada estável.
 * Só então o backoff é zerado: um socket que abre e cai em seguida (ex.: o
 * servidor aceita e derruba) não reinicia o ciclo em 1s.
 */
export const SOCKET_STABLE_CONNECTION_MS = 5000;

/** Delay de reconexão para a tentativa (0-based), limitado à sequência acima. */
export function reconnectDelayMs(attempt: number): number {
  const index = Math.min(
    Math.max(0, Math.trunc(attempt)),
    SOCKET_RECONNECT_DELAYS_MS.length - 1,
  );
  return SOCKET_RECONNECT_DELAYS_MS[index];
}

interface SocketState {
  appId: string;
  status: TelemetrySocketStatus;
}

export function useTelemetrySocket(
  appId: string,
  onMessage: (item: TelemetryItem) => void,
): TelemetrySocketStatus {
  const onMessageRef = useRef(onMessage);
  const [state, setState] = useState<SocketState>(() => ({
    appId,
    status: 'connecting',
  }));

  useEffect(() => {
    onMessageRef.current = onMessage;
  }, [onMessage]);

  useEffect(() => {
    if (!appId) return;

    // Só este efeito pode reportar status enquanto estiver ativo. Eventos de um
    // socket já substituído (StrictMode re-monta o efeito) devem ser ignorados,
    // senão um `onclose` atrasado sobrescreve o status do socket atual.
    let active = true;
    let ws: WebSocket | null = null;
    let reconnectTimer: ReturnType<typeof setTimeout> | null = null;
    let connectTimeout: ReturnType<typeof setTimeout> | null = null;
    let stableTimer: ReturnType<typeof setTimeout> | null = null;
    let reconnectAttempt = 0;
    let connecting = false;
    let attemptCounter = 0;

    const update = (status: TelemetrySocketStatus) => {
      if (active) setState({ appId, status });
    };

    const clearConnectTimeout = () => {
      if (connectTimeout) {
        clearTimeout(connectTimeout);
        connectTimeout = null;
      }
    };

    const clearReconnectTimer = () => {
      if (reconnectTimer) {
        clearTimeout(reconnectTimer);
        reconnectTimer = null;
      }
    };

    const clearStableTimer = () => {
      if (stableTimer) {
        clearTimeout(stableTimer);
        stableTimer = null;
      }
    };

    const scheduleReconnect = () => {
      if (!active || reconnectTimer) return;
      // A conexão caiu antes de completar a janela de estabilidade: mantém o
      // backoff atual em vez de zerá-lo.
      clearStableTimer();
      const delay = reconnectDelayMs(reconnectAttempt);
      reconnectAttempt += 1;
      update('offline');
      reconnectTimer = setTimeout(() => {
        reconnectTimer = null;
        void connect();
      }, delay);
    };

    const connect = async () => {
      if (!active || connecting) return;
      const attemptId = ++attemptCounter;
      connecting = true;
      clearConnectTimeout();

      // O timeout cobre tanto o fetch do ticket quanto o handshake WebSocket.
      // Sem ele, um fetchWsTicket que nunca resolve deixaria o status preso em
      // `connecting` e nenhuma reconexão seria agendada.
      let timedOut = false;
      connectTimeout = setTimeout(() => {
        connectTimeout = null;
        if (!active || attemptId !== attemptCounter) return;
        timedOut = true;
        connecting = false;
        update('offline');
        ws?.close();
        scheduleReconnect();
      }, SOCKET_CONNECT_TIMEOUT_MS);

      let ticket: string;
      try {
        ticket = await fetchWsTicket(appId);
      } catch {
        if (!active || timedOut || attemptId !== attemptCounter) return;
        connecting = false;
        clearConnectTimeout();
        scheduleReconnect();
        return;
      }
      if (!active || timedOut || attemptId !== attemptCounter) {
        connecting = false;
        return;
      }

      // A tentativa inicial usa `connecting`; durante reconexões o status segue
      // `offline` para manter o fallback REST ativo até o socket abrir.
      const socket = new WebSocket(buildTelemetrySocketUrl(appId, ticket));
      ws = socket;

      // `onerror` e `onclose` podem disparar para a mesma falha; o guard evita
      // agendar duas reconexões. Eventos de uma tentativa antiga são ignorados.
      let opened = false;
      let disconnectHandled = false;
      const handleDisconnect = () => {
        if (disconnectHandled || attemptId !== attemptCounter) return;
        disconnectHandled = true;
        connecting = false;
        clearConnectTimeout();
        scheduleReconnect();
      };

      socket.onopen = () => {
        if (attemptId !== attemptCounter || opened || disconnectHandled) return;
        if (timedOut) {
          socket.close();
          return;
        }
        opened = true;
        connecting = false;
        clearConnectTimeout();
        // Zera o backoff só depois da janela de estabilidade: abrir e cair em
        // seguida não deve reiniciar o ciclo de reconexão em 1s.
        clearStableTimer();
        stableTimer = setTimeout(() => {
          stableTimer = null;
          if (active && attemptId === attemptCounter) reconnectAttempt = 0;
        }, SOCKET_STABLE_CONNECTION_MS);
        update('online');
      };
      socket.onmessage = (event) => {
        if (attemptId !== attemptCounter) return;
        const item = parseTelemetryMessage(event.data);
        if (item) onMessageRef.current(item);
      };
      socket.onerror = () => {
        handleDisconnect();
      };
      socket.onclose = () => {
        handleDisconnect();
      };
    };

    void connect();

    return () => {
      active = false;
      clearConnectTimeout();
      clearReconnectTimer();
      clearStableTimer();
      ws?.close();
    };
  }, [appId]);

  // Enquanto o estado pertence a outro appId, ainda não há veredito: connecting.
  return state.appId === appId ? state.status : 'connecting';
}
