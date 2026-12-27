import { atomicWrite } from './updateDownload';

export function createBootReceipt() {
  let ipc = false;
  let loaded = false;
  let sent = false;
  function confirm() {
    const file = process.env.PARTICRAFT_BOOT_OK_PATH;
    if (!file || !ipc || !loaded || sent) return;
    try {
      atomicWrite(file, 'OK');
      sent = true;
      delete process.env.PARTICRAFT_BOOT_OK_PATH;
    } catch (error) {
      console.error('Could not confirm Studio startup', error);
    }
  }
  return {
    ipcReady() {
      ipc = true;
      confirm();
    },
    windowReady() {
      loaded = true;
      confirm();
    },
  };
}

export const bootReceipt = createBootReceipt();
