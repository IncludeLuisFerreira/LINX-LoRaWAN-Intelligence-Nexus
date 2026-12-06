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

/** Base do backoff de reconexão: 1s, 2s, 4s, 8s... */
export const SOCKET_RECONNECT_BASE_MS = 1000;

/** Teto do backoff de reconexão. */
export const SOCKET_RECONNECT_MAX_MS = 30000;

/** Backoff exponencial (1s, 2s, 4s, 8s...) limitado a 30s. */
export function reconnectDelayMs(attempt: number): number {
  return Math.min(
    SOCKET_RECONNECT_BASE_MS * 2 ** attempt,
    SOCKET_RECONNECT_MAX_MS,
  );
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

    const scheduleReconnect = () => {
      if (!active || reconnectTimer) return;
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
        reconnectAttempt = 0;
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
      ws?.close();
    };
  }, [appId]);

  // Enquanto o estado pertence a outro appId, ainda não há veredito: connecting.
  return state.appId === appId ? state.status : 'connecting';
}
