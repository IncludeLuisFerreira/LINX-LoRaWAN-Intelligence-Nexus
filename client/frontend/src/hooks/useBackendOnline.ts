import { useSyncExternalStore } from 'react';
import {
  getBackendOnlineSnapshot,
  subscribeBackendOnline,
} from '../services/api';

/**
 * Indica se o backend está acessível segundo o interceptor de resposta.
 * `false` quando a última falha foi 5xx, timeout ou erro de rede; volta a
 * `true` na primeira resposta bem-sucedida. Usa `useSyncExternalStore` para
 * compartilhar a fonte de verdade mantida em `services/api.ts`.
 */
export function useBackendOnline(): boolean {
  return useSyncExternalStore(
    subscribeBackendOnline,
    getBackendOnlineSnapshot,
    getBackendOnlineSnapshot,
  );
}
