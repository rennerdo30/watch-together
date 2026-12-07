import path from 'node:path';
import { fileURLToPath } from 'node:url';
import react from '@vitejs/plugin-react';
import tailwindcss from '@tailwindcss/vite';
import { defineConfig, type Plugin } from 'vite';
import { COLOR_MODE_BOOTSTRAP_SCRIPT } from './lib/color-mode.ts';
import { ACCENT_BOOTSTRAP_SCRIPT } from './lib/themes.ts';

const rootDir = path.dirname(fileURLToPath(import.meta.url));

/**
 * Inject the colour-scheme and accent bootstrap scripts into `<head>` before
 * first paint, sourced directly from `lib/color-mode.ts` and `lib/themes.ts`
 * so the storage keys and default palette never drift out of sync.
 */
function themeBootstrapPlugin(): Plugin {
  return {
    name: 'watch-together-theme-bootstrap',
    transformIndexHtml() {
      return [
        {
          tag: 'script',
          children: COLOR_MODE_BOOTSTRAP_SCRIPT,
          injectTo: 'head-prepend',
        },
        {
          tag: 'script',
          children: ACCENT_BOOTSTRAP_SCRIPT,
          injectTo: 'head-prepend',
        },
      ];
    },
  };
}

export default defineConfig({
  plugins: [react(), tailwindcss(), themeBootstrapPlugin()],
  resolve: {
    alias: {
      '@': rootDir,
    },
  },
  server: {
    host: true,
    port: 3000,
    proxy: {
      '/api': {
        target: 'http://localhost:8000',
        changeOrigin: true,
      },
      '/ws': {
        target: 'ws://localhost:8000',
        ws: true,
      },
    },
  },
  preview: {
    host: true,
    port: 3000,
  },
  build: {
    outDir: 'dist',
    sourcemap: false,
  },
});
