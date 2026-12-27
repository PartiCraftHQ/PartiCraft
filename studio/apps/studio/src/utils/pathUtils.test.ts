import os from 'node:os';
import path from 'node:path';
import { describe, expect, it } from 'vitest';
import { isAbsolutePartiCraftPath, resolvePartiCraftPathRoot, sanitizePartiCraftPathRoot } from './pathUtils';

describe('resolvePartiCraftPathRoot', () => {
  it('rejects empty and relative values', () => {
    expect(resolvePartiCraftPathRoot(undefined)).toBeUndefined();
    expect(resolvePartiCraftPathRoot('   ')).toBeUndefined();
    expect(resolvePartiCraftPathRoot('relative/root')).toBeUndefined();
  });

  it('retains absolute paths without requiring them to exist', () => {
    const absolute = path.resolve('nonexistent-particraft-root');
    expect(resolvePartiCraftPathRoot(`  ${absolute}  `)).toBe(absolute);
  });

  it('expands a home-relative root before validation', () => {
    expect(resolvePartiCraftPathRoot('~')).toBe(os.homedir());
  });

  it('removes a rejected value from the child-process environment', () => {
    const env = { PARTICRAFT_PATH_ROOT: 'relative/root' };
    expect(sanitizePartiCraftPathRoot(env)).toBeUndefined();
    expect(env).not.toHaveProperty('PARTICRAFT_PATH_ROOT');
  });

  it('matches Rust absolute-path handling on Windows', () => {
    expect(isAbsolutePartiCraftPath('C:\\Apps\\particraft\\root', 'win32')).toBe(true);
    expect(isAbsolutePartiCraftPath('\\\\server\\share\\particraft', 'win32')).toBe(true);
    expect(isAbsolutePartiCraftPath('C:particraft\\root', 'win32')).toBe(false);
    expect(isAbsolutePartiCraftPath('\\particraft\\root', 'win32')).toBe(false);
    expect(isAbsolutePartiCraftPath('/particraft/root', 'win32')).toBe(false);
  });
});
