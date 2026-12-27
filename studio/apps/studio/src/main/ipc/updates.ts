import { ipcMain, shell } from 'electron';
import { githubUpdateService } from '../githubUpdateService';

export function registerUpdateIpc(service = githubUpdateService) {
  for (const action of ['prepare', 'apply'] as const) {
    ipcMain.handle('updates:' + action, async (event, version: string) => {
      const { requireRegularRendererWindow } = await import('../windows');
      requireRegularRendererWindow(event);
      await service[action](version);
    });
  }
  ipcMain.handle('updates:get-state', () => service.getState());
  ipcMain.handle('updates:check', () => service.check({ manual: true }));
  ipcMain.handle('updates:set-auto-check', (_event, enabled: boolean) =>
    service.setAutoCheck(enabled)
  );
  ipcMain.handle('updates:open-release', async (_event, url: unknown) => {
    const resolved = await service.resolveOpenReleaseUrl(url);
    if (!resolved) {
      return false;
    }
    await shell.openExternal(resolved);
    return true;
  });
}
