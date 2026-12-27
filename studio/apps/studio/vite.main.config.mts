import { defineConfig } from 'vite';
import { workspaceAliases } from './vite.workspace.mts';

export default defineConfig(({ command }) => ({
  resolve: { alias: workspaceAliases },
  define: { 'process.env.PARTICRAFT_BUNDLE_NAME': JSON.stringify('Tianix') },
  esbuild: command === 'build' ? { legalComments: 'none', drop: ['debugger'] } : undefined,
  build: {
    sourcemap: false,
    minify: command === 'build' ? 'esbuild' : false,
  },
}));
