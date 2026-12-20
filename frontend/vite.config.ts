import { defineConfig } from 'vite';
import react from '@vitejs/plugin-react';

// Backend (FastAPI) defaults to http://127.0.0.1:8099 in dev.
export default defineConfig({
  plugins: [react()],
  build: {
    outDir: 'dist',
    sourcemap: false,
  },
  server: {
    port: 5173,
    proxy: {
      '/api': { target: 'http://127.0.0.1:8099', changeOrigin: true },
      '/ws': { target: 'ws://127.0.0.1:8099', ws: true },
      '/media': { target: 'http://127.0.0.1:8099', changeOrigin: true },
    },
  },
});
