/**
 * Canal de autenticação entre abas (`BroadcastChannel`).
 *
 * O logout precisa refletir nas demais abas da mesma origem sem persistir
 * nada (o access token vive apenas em memória). `BroadcastChannel` entrega
 * uma mensagem explícita e não dispara na própria aba, que já executou o
 * logout. Browsers antigos não têm a API: as funções viram no-op.
 */
export const AUTH_CHANNEL_NAME = 'linx-auth';

export type AuthChannelMessage = { type: 'logout' };

function openChannel(): BroadcastChannel | null {
  if (typeof BroadcastChannel === 'undefined') return null;
  try {
    return new BroadcastChannel(AUTH_CHANNEL_NAME);
  } catch {
    // API presente mas bloqueada (ex.: iframe restrito): degrada para no-op.
    return null;
  }
}

/**
 * Escuta o logout das outras abas. Devolve o cleanup, que fecha o canal.
 */
export function subscribeAuthChannel(onLogout: () => void): () => void {
  const channel = openChannel();
  if (!channel) return () => {};

  channel.onmessage = (event: MessageEvent) => {
    const message = event.data as AuthChannelMessage | null;
    if (message?.type === 'logout') onLogout();
  };

  return () => {
    channel.onmessage = null;
    channel.close();
  };
}

/** Avisa as demais abas da mesma origem que a sessão foi encerrada. */
export function broadcastLogout(): void {
  const channel = openChannel();
  if (!channel) return;

  try {
    channel.postMessage({ type: 'logout' } satisfies AuthChannelMessage);
  } catch {
    // Canal indisponível: o estado local desta aba já foi limpo.
  } finally {
    channel.close();
  }
}
