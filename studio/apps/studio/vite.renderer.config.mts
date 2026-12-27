import { defineConfig } from 'vite';
import tailwindcss from '@tailwindcss/vite';
import react from '@vitejs/plugin-react';
import { fileURLToPath } from 'node:url';
import { workspaceAliases } from './vite.workspace.mts';

export default defineConfig(({ command }) => ({
  cacheDir: fileURLToPath(new URL('../../.local/data/cache/vite-renderer', import.meta.url)),
  resolve: { alias: workspaceAliases },
  define: {
    'process.env.PARTICRAFT_TUNNEL': JSON.stringify(
      process.env.PARTICRAFT_TUNNEL !== 'no' && process.env.PARTICRAFT_TUNNEL !== 'none'
    ),
  },
  plugins: [react(), tailwindcss()],
  esbuild: command === 'build' ? { legalComments: 'none', drop: ['debugger'] } : undefined,
  optimizeDeps: {
    exclude: ['@tianix/agent-client'],
    include: ['@modelcontextprotocol/ext-apps/app-bridge'],
  },
  build: {
    target: 'esnext',
    sourcemap: false,
    minify: command === 'build' ? 'esbuild' : false,
  },
}));
