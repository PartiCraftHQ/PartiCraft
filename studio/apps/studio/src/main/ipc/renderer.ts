import { BrowserWindow, ipcMain } from 'electron';
import path from 'node:path';
import type { HistoryCursor } from '../../sessionHistory';
import { readHistoryPage } from '../../sessionHistoryMain';
import { readTokenUsageSeries } from '../../tokenUsageMain';
import { dataRoot } from '../../tianix/bootstrap';
import log from '../../utils/logger';
import { openExternalUrl } from '../../utils/openExternalUrl';
import { agentServeLeases } from '../agentProcess';
import { pendingDeepLinks, reactReadyWindows } from '../protocol';
import { getConfiguredPartiCraftLocale } from '../settings';
import {
  pendingInitialMessageNoAutoSubmit,
  pendingInitialMessages,
  requireRegularRendererWindow,
} from '../windows';

export function registerRendererReadyIpc() {
  ipcMain.on('react-ready', (event) => {
    log.info('React ready event received');

    // Get the window that sent the react-ready event
    const window = BrowserWindow.fromWebContents(event.sender);
    const windowId = window?.id;

    if (windowId !== undefined) {
      reactReadyWindows.add(windowId);
    }

    // Send any pending initial message for this window
    if (windowId && pendingInitialMessages.has(windowId)) {
      const initialMessage = pendingInitialMessages.get(windowId)!;
      const noAutoSubmit = pendingInitialMessageNoAutoSubmit.has(windowId);
      log.info('Sending pending initial message to window:', initialMessage);
      window.webContents.send('set-initial-message', initialMessage, { noAutoSubmit });
      pendingInitialMessages.delete(windowId);
      pendingInitialMessageNoAutoSubmit.delete(windowId);
    }

    if (windowId && pendingDeepLinks.has(windowId) && window) {
      const deepLinkUrl = pendingDeepLinks.get(windowId)!;
      pendingDeepLinks.delete(windowId);
      log.info('Processing pending deep link for window:', windowId);
      try {
        const parsedUrl = new URL(deepLinkUrl);
        if (parsedUrl.hostname === 'extension') {
          window.webContents.send('add-extension', deepLinkUrl);
        }
      } catch (error) {
        log.error('Error processing pending deep link:', error);
      }
    }
  });

  ipcMain.handle('open-external', async (event, url: string) => {
    const senderWindow = BrowserWindow.fromWebContents(event.sender) ?? undefined;
    return openExternalUrl(url, senderWindow, getConfiguredPartiCraftLocale());
  });
}

export function registerSessionIpc() {
  ipcMain.handle('get-secret-key', (event) => {
    const windowId = BrowserWindow.fromWebContents(event.sender)?.id;
    if (!windowId) {
      return null;
    }
    return agentServeLeases.getSecretKey(windowId) ?? null;
  });

  ipcMain.handle('get-acp-url', async (event) => {
    const windowId = BrowserWindow.fromWebContents(event.sender)?.id;
    if (!windowId) {
      return null;
    }
    return agentServeLeases.getAcpUrl(windowId) ?? null;
  });

  ipcMain.handle('token-usage:series', (event, boundaries: number[]) => {
    requireRegularRendererWindow(event);
    const windowId = BrowserWindow.fromWebContents(event.sender)?.id;
    if (!windowId || !agentServeLeases.hasLocalBackend(windowId)) return null;
    return readTokenUsageSeries(
      [
        path.join(dataRoot, 'particraft-agent', 'sessions.sqlite3'),
        path.join(dataRoot, 'agent', 'data', 'sessions', 'sessions.db'),
      ],
      boundaries
    );
  });

  ipcMain.handle('session-history:page', (event, sessionId: string, before?: HistoryCursor) => {
    requireRegularRendererWindow(event);
    // An external backend has a different history authority; never substitute a
    // coincidentally matching local session id for its records.
    const windowId = BrowserWindow.fromWebContents(event.sender)?.id;
    if (!windowId || !agentServeLeases.hasLocalBackend(windowId)) return null;
    return readHistoryPage(
      path.join(dataRoot, 'agent', 'data', 'sessions', 'sessions.db'),
      sessionId,
      before
    );
  });
}
