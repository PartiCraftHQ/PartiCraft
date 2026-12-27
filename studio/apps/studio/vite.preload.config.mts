import { defineConfig } from 'vite';
import { workspaceAliases } from './vite.workspace.mts';

export default defineConfig(({ command }) => ({
  resolve: { alias: workspaceAliases },
  esbuild: command === 'build' ? { legalComments: 'none', drop: ['debugger'] } : undefined,
  build: {
    ssr: true,
    sourcemap: false,
    minify: command === 'build' ? 'esbuild' : false,
    outDir: '.vite/build',
    rollupOptions: {
      input: 'src/preload.ts',
      output: {
        format: 'cjs',
        entryFileNames: 'preload.js',
      },
      external: ['electron'],
    },
  },
}));
