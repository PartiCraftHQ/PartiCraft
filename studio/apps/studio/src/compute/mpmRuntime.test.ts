import { describe, expect, it, vi } from 'vitest';

// A synthetic next version verifies that display defaults follow the lock,
// rather than another version literal that must be edited on every release.
vi.mock('../../../../packaging/windows/mpm-runtime.lock.json', () => ({
  default: { solver: { version: '9.8.7' } },
}));

describe('pinned desktop MPM identity', () => {
  it('uses the build lock for the default label/version while preserving the historical state identity', async () => {
    const { DEFAULT_SOLVER } = await import('./types');
    const { MPM_STATE_DIRECTORY } = await import('./mpmRuntime');
    expect(DEFAULT_SOLVER).toMatchObject({
      id: 'mpm',
      adapter: 'mpm',
      label: '物质点求解器 9.8.7',
      version: '9.8.7',
    });
    expect(MPM_STATE_DIRECTORY).toBe('solver-mpm-2.0.0');
  });
});
