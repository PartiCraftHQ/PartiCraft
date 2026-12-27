import { app } from 'electron';
import { mkdtempSync, rmSync, writeFileSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { join } from 'node:path';
import { expect, it, vi } from 'vitest';
import { getSettings, getSettingsFilePath, writeSettingsFile } from './settings';

it('migrates missing or invalid sidebar settings and keeps explicit false after disk reload', () => {
  const dir = mkdtempSync(join(tmpdir(), 'studio-sidebar-'));
  const getPath = vi.spyOn(app, 'getPath').mockReturnValue(dir);
  try {
    for (const transparentSidebar of [undefined, 'false', null]) {
      writeFileSync(getSettingsFilePath(), JSON.stringify({ transparentSidebar, homePageBackground: 'blank' }));
      expect(getSettings().transparentSidebar).toBe(true);
    }
    writeSettingsFile({ ...getSettings(), transparentSidebar: false });
    expect(getSettings()).toMatchObject({ transparentSidebar: false, homePageBackground: 'blank' });
  } finally {
    getPath.mockRestore();
    rmSync(dir, { recursive: true, force: true });
  }
});
