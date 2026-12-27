/// <reference types="vitest" />
import { defineConfig } from 'vitest/config';
import react from '@vitejs/plugin-react';
import { resolve } from 'node:path';
import { workspaceAliases } from './vite.workspace.mts';

const cfg = {
  plugins: [react()],
  resolve: {
    alias: {
      ...workspaceAliases,
      '@': resolve(__dirname, './src'),
    },
  },
  test: {
    globals: true,
    // Leave memory/CPU available to the live desktop and real solver during development.
    maxWorkers: 4,
    environment: 'jsdom',
    setupFiles: ['./src/test/setup.ts'],
    css: true,
    include: ['src/**/*.{test,spec}.{js,jsx,ts,tsx}'],
  },
} satisfies Record<string, any>;

export default defineConfig(cfg as any);
