import { fileURLToPath } from 'node:url';

// Always build the maintained workspace client. An initialized installation
// may contain an older compiled snapshot of this first-party package.
export const workspaceAliases = {
  '@tianix/agent-client': fileURLToPath(
    new URL('../../packages/agent-client/src/index.ts', import.meta.url)
  ),
};
