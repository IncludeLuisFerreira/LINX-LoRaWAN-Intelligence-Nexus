// @ts-check
import { defineConfig } from 'astro/config';

// Site institucional 100% estático. A autenticação Cognito é server-side no
// identity_api; em dev o Vite encaminha /api/* para localhost:8000.
export default defineConfig({
  output: 'static',
  // Mantém a proteção de origem para qualquer rota on-demand futura.
  security: { checkOrigin: true },
  vite: {
    server: {
      proxy: {
        '/api': {
          target: 'http://localhost:8000',
          changeOrigin: false,
        },
      },
    },
  },
});
