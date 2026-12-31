import { defineConfig, loadEnv } from 'vite';
import react from '@vitejs/plugin-react';
import tailwindcss from '@tailwindcss/vite';

export default defineConfig(({ mode }) => {
  const env = loadEnv(mode, '.', '');
  const configBackendTarget = env.VITE_CONFIG_BACKEND_URL || 'http://localhost:8001';
  const inferenceBackendTarget = env.VITE_INFERENCE_BACKEND_URL || 'http://localhost:8000';

  return {
    plugins: [react(), tailwindcss()],
    server: {
      port: 5173,
      host: true,
      proxy: {
        '/api/v1/infer': {
          target: inferenceBackendTarget,
          changeOrigin: true,
        },
        '/api/v1/uploads': {
          target: inferenceBackendTarget,
          changeOrigin: true,
        },
        '/api/v1/evidence': {
          target: inferenceBackendTarget,
          changeOrigin: true,
        },
        '/api': {
          target: configBackendTarget,
          changeOrigin: true,
        },
      },
    },
  };
});
