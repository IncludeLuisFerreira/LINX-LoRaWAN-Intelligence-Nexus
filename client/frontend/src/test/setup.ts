import '@testing-library/jest-dom/vitest';
import { configureApiRetry } from '../services/api';

// Os testes de UI esperam que erros 5xx apareçam imediatamente; desliga o
// retry por padrão. `src/services/api.test.ts` reativa a política para
// validar backoff/limite de tentativas.
configureApiRetry({ maxRetries: 0 });

if (!('ResizeObserver' in globalThis)) {
  class ResizeObserverStub {
    observe() {}
    unobserve() {}
    disconnect() {}
  }
  globalThis.ResizeObserver =
    ResizeObserverStub as unknown as typeof ResizeObserver;
}
