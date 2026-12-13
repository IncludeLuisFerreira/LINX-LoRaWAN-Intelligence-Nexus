import react from '@vitejs/plugin-react';
import { defineConfig, loadEnv } from 'vite';

// https://vite.dev/config/
export default defineConfig(({ mode }) => {
  const env = loadEnv(mode, process.cwd(), 'VITE_');
  return {
    plugins: [react()],
    server: {
      proxy: {
        // O /api usa o access JWT do browser; não injetar token de serviço.
        '/api': {
          target: 'http://localhost:8000',
          changeOrigin: true,
        },
        // Status do Sistema (#102): /health é servido pelo gateway/identity_api.
        '/health': {
          target: 'http://localhost:8000',
          changeOrigin: true,
        },
        // O /ws usa ticket efêmero (?ticket=) validado pelo telemetry_consumer.
        '/ws': {
          target: env.VITE_WS_PROXY_TARGET || 'http://localhost:8011',
          changeOrigin: true,
          ws: true,
        },
      },
    },
  };
});
