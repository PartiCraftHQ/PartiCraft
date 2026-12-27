import path from 'node:path';
import { afterEach, describe, expect, it, vi } from 'vitest';

const mocks = vi.hoisted(() => ({
  isPackaged: false,
  appPath: process.cwd(),
  existsSync: vi.fn(() => true),
}));

vi.mock('electron', () => ({
  app: {
    get isPackaged() {
      return mocks.isPackaged;
    },
    getAppPath: () => mocks.appPath,
  },
}));

vi.mock('node:fs', async (importOriginal) => ({
  ...(await importOriginal<typeof import('node:fs')>()),
  existsSync: mocks.existsSync,
  default: {
    ...(await importOriginal<typeof import('node:fs')>()),
    existsSync: mocks.existsSync,
  },
}));

import { hostModule } from './hostModule';

describe('hostModule', () => {
  afterEach(() => {
    mocks.isPackaged = false;
    mocks.appPath = process.cwd();
    mocks.existsSync.mockReset();
    mocks.existsSync.mockReturnValue(true);
  });

  it('injects worktree source paths in unpackaged dev mode for packages and services', () => {
    mocks.appPath = path.resolve('C:/wt/frontend-studio/apps/studio');

    const agentArgs = hostModule('particraft-agent', 'particraft_agent');
    expect(agentArgs).toContain('-c');
    expect(agentArgs.slice(-2)).toEqual([
      path.resolve('C:/wt/frontend-studio/services/particraft-agent/src'),
      'particraft_agent',
    ]);

    const cadArgs = hostModule('cad-runtime', 'particraft_cad');
    expect(cadArgs).toContain('-c');
    expect(cadArgs.slice(-2)).toEqual([
      path.resolve('C:/wt/frontend-studio/packages/cad-runtime/src'),
      'particraft_cad',
    ]);

    const mcpArgs = hostModule('solver-mcp', 'tianix_solver_mcp.project_python');
    expect(mcpArgs).toContain('-c');
    expect(mcpArgs.slice(-2)).toEqual([
      path.resolve('C:/wt/frontend-studio/packages/solver-mcp/src'),
      'tianix_solver_mcp.project_python',
    ]);
  });

  it('keeps standard -m module launch in packaged builds and when source directory is absent', () => {
    mocks.isPackaged = true;
    expect(hostModule('particraft-agent', 'particraft_agent')).toEqual([
      '-I',
      '-B',
      '-X',
      'utf8',
      '-m',
      'particraft_agent',
    ]);

    mocks.isPackaged = false;
    mocks.existsSync.mockReturnValue(false);
    expect(hostModule('cad-runtime', 'particraft_cad')).toEqual([
      '-I',
      '-B',
      '-X',
      'utf8',
      '-m',
      'particraft_cad',
    ]);
  });
});
