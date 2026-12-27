import { app, BrowserWindow } from 'electron';
import fs from 'node:fs';
import path from 'node:path';
import { dataRoot, preprocessingOnly, projectsRoot } from '../tianix/bootstrap';
import { errorMessage } from '../utils/conversionUtils';
import log from '../utils/logger';
import { loadRecentDirs } from '../utils/recentDirs';
import { isDesktopLink, PRODUCT_LINK_SCHEME } from '../utils/productLinks';
import { queueLaunchArchive } from './launchArchives';
import { parseArgs } from './configuration';
import { createChat, createNewWindow, getRegularWindows } from './windows';

interface RecipeDeeplinkData {
  config: string;
  parameters?: Record<string, string>;
}

function parseRecipeDeeplink(url: string): RecipeDeeplinkData | undefined {
  const parsedUrl = new URL(url);
  let recipeDeeplink = parsedUrl.searchParams.get('config');
  if (recipeDeeplink && !url.includes(recipeDeeplink)) {
    // URLSearchParams decodes + as space, which can break encoded configs
    // Parse raw query to preserve "+" characters in values like config
    const search = parsedUrl.search || '';
    const configMatch = search.match(/(?:[?&])config=([^&]*)/);
    let recipeDeeplinkTmp = configMatch ? configMatch[1] : null;
    if (recipeDeeplinkTmp) {
      try {
        recipeDeeplink = decodeURIComponent(recipeDeeplinkTmp);
      } catch (error) {
        console.error('[Main] parseRecipeDeeplink - Failed to decode:', errorMessage(error));
        return undefined;
      }
    }
  }
  if (!recipeDeeplink) {
    return undefined;
  }

  // Extract all query parameters except 'config' and 'scheduledJob' as recipe parameters
  // Use raw query string parsing to preserve '+' characters (consistent with config handling)
  const parameters: Record<string, string> = {};
  const search = parsedUrl.search || '';
  const paramMatches = search.matchAll(/[?&]([^=&]+)=([^&]*)/g);

  for (const match of paramMatches) {
    const key = match[1];
    const rawValue = match[2];

    if (key !== 'config' && key !== 'scheduledJob') {
      try {
        parameters[key] = decodeURIComponent(rawValue);
      } catch {
        // If decoding fails, use raw value
        parameters[key] = rawValue;
      }
    }
  }

  return {
    config: recipeDeeplink,
    parameters: Object.keys(parameters).length > 0 ? parameters : undefined,
  };
}

// Windows forwards deep links to the process holding the single-instance lock.
let gotTheLock: boolean;

export let openUrlHandledLaunch = false;

export const pendingDeepLinks = new Map<number, string>();

function queuePendingDeepLink(windowId: number, url: string): void {
  if (pendingDeepLinks.get(windowId) === url) {
    return;
  }
  pendingDeepLinks.set(windowId, url);
}

export const reactReadyWindows = new Set<number>();

function getResumeSessionId(parsedUrl: URL): string | null {
  try {
    const sessionId = decodeURIComponent(parsedUrl.pathname.replace(/^\/+/, '')).trim();
    return sessionId || null;
  } catch {
    return null;
  }
}

async function createResumeChatWindow(parsedUrl: URL, dir?: string): Promise<boolean> {
  const resumeSessionId = getResumeSessionId(parsedUrl);
  if (!resumeSessionId) {
    log.warn('Cannot resume a conversation without its session ID');
    return false;
  }

  await createChat(app, { dir, resumeSessionId });
  return true;
}

async function handleProtocolUrl(url: string, parsedUrl: URL) {
  if (!url) return;

  const recentDirs = loadRecentDirs();
  const openDir = recentDirs.length > 0 ? recentDirs[0] : null;

  if (parsedUrl.hostname === 'new-session') {
    const prompt = parsedUrl.searchParams.get('prompt') || undefined;
    await createChat(app, {
      dir: openDir || undefined,
      initialMessage: prompt,
      initialMessageNoAutoSubmit: prompt !== undefined,
    });
    return;
  } else if (parsedUrl.hostname === 'resume') {
    await createResumeChatWindow(parsedUrl, openDir || undefined);
    return;
  } else if (parsedUrl.hostname === 'bot' || parsedUrl.hostname === 'recipe') {
    const existingWindows = BrowserWindow.getAllWindows();
    const targetWindow =
      existingWindows.length > 0
        ? existingWindows[0]
        : await createChat(app, { dir: openDir || undefined });
    if (!targetWindow) return;
    await processProtocolUrl(url, parsedUrl, targetWindow);
  } else {
    const regularWindows = getRegularWindows();
    let targetWindow: BrowserWindow | undefined;
    if (regularWindows.length > 0) {
      targetWindow = regularWindows[0];
      if (targetWindow.isMinimized()) {
        targetWindow.restore();
      }
      targetWindow.focus();
    } else {
      targetWindow = await createChat(app, { dir: openDir || undefined });
    }

    if (!targetWindow) return;

    if (targetWindow.webContents.isLoadingMainFrame()) {
      queuePendingDeepLink(targetWindow.id, url);
    } else {
      await processProtocolUrl(url, parsedUrl, targetWindow);
    }
  }
}

async function processProtocolUrl(url: string, parsedUrl: URL, window: BrowserWindow) {
  const recentDirs = loadRecentDirs();
  const openDir = recentDirs.length > 0 ? recentDirs[0] : null;

  if (parsedUrl.hostname === 'extension') {
    window.webContents.send('add-extension', url);
  } else if (parsedUrl.hostname === 'bot' || parsedUrl.hostname === 'recipe') {
    const deeplinkData = parseRecipeDeeplink(url);
    const scheduledJobId = parsedUrl.searchParams.get('scheduledJob');

    await createChat(app, {
      dir: openDir || undefined,
      recipeDeeplink: deeplinkData?.config,
      scheduledJobId: scheduledJobId || undefined,
      recipeParameters: deeplinkData?.parameters,
    });
  }
}

// Bootstrap and identity have already run. Only the fixture's pre-seeded marker
// authorizes isolation, never the timestamped marker written by identity.
function validateProtocolIsolation(): void {
  const fullyQualified = (dir: string) =>
    path.isAbsolute(dir) && (process.platform !== 'win32' || path.parse(dir).root.length > 1);
  const roots: string[] = [];
  for (const [key, runtime] of [
    ['PARTICRAFT_USER_DATA_DIR', app.getPath('userData')],
    ['TIANIX_DATA_DIR', dataRoot],
    ['TIANIX_PROJECTS_DIR', projectsRoot],
  ] as const) {
    const requested = process.env[key];
    if (
      !requested ||
      !fullyQualified(requested) ||
      !fullyQualified(runtime) ||
      path.relative(requested, runtime) !== '' ||
      !fs.statSync(runtime).isDirectory()
    ) {
      throw new Error(`Invalid isolated directory: ${key}`);
    }
    const root = fs.realpathSync.native(runtime);
    if (
      root === path.parse(root).root ||
      roots.some(
        (other) =>
          root === other || root.startsWith(other + path.sep) || other.startsWith(root + path.sep)
      )
    ) {
      throw new Error(`Expected independent directory: ${key}`);
    }
    roots.push(root);
  }

  const marker = path.join(roots[0], 'PartiCraft-Compare-Seeded.flag');
  if (
    !fs.lstatSync(marker).isFile() ||
    fs.readFileSync(marker, 'utf8') !== 'PartiCraft-Isolated-Protocol-v1'
  ) {
    throw new Error('Invalid isolated protocol marker');
  }
}

export function registerProtocolHandlers(): boolean {
  if (process.env.ENABLE_PLAYWRIGHT) {
    const debugPort = process.env.PLAYWRIGHT_DEBUG_PORT || '9222';
    console.log(`[Main] Enabling Playwright remote debugging on port ${debugPort}`);
    app.commandLine.appendSwitch('remote-debugging-port', debugPort);
  }

  if (!preprocessingOnly && process.env.PARTICRAFT_SKIP_PROTOCOL_REGISTRATION === '1') {
    try {
      validateProtocolIsolation();
    } catch (error) {
      log.error('[Main] Refusing unsafe isolated startup', errorMessage(error));
      app.quit();
      return false;
    }
  } else if (!preprocessingOnly) {
    app.setAsDefaultProtocolClient(PRODUCT_LINK_SCHEME);
    app.setAsDefaultProtocolClient('tianix');
  }

  gotTheLock = app.requestSingleInstanceLock();

  if (!gotTheLock) {
    app.quit();
    return false;
  } else {
    app.on('second-instance', (_event, commandLine) => {
      const protocolUrl = commandLine.find(isDesktopLink);
      const openArchive = !protocolUrl && queueLaunchArchive(commandLine, app.isPackaged);
      if (protocolUrl) {
        const parsedUrl = new URL(protocolUrl);
        // If it's a bot/recipe URL, handle it directly by creating a new window
        if (parsedUrl.hostname === 'bot' || parsedUrl.hostname === 'recipe') {
          app.whenReady().then(async () => {
            const recentDirs = loadRecentDirs();
            const openDir = recentDirs.length > 0 ? recentDirs[0] : null;

            const deeplinkData = parseRecipeDeeplink(protocolUrl);
            const scheduledJobId = parsedUrl.searchParams.get('scheduledJob');

            await createChat(app, {
              dir: openDir || undefined,
              recipeDeeplink: deeplinkData?.config,
              scheduledJobId: scheduledJobId || undefined,
              recipeParameters: deeplinkData?.parameters,
            });
          });
          return; // Skip the rest of the handler
        }

        // Handle new-session URL by creating a fresh chat window
        if (parsedUrl.hostname === 'new-session') {
          app.whenReady().then(async () => {
            const recentDirs = loadRecentDirs();
            const openDir = recentDirs.length > 0 ? recentDirs[0] : null;
            const prompt = parsedUrl.searchParams.get('prompt') || undefined;
            await createChat(app, {
              dir: openDir || undefined,
              initialMessage: prompt,
              initialMessageNoAutoSubmit: prompt !== undefined,
            });
          });
          return;
        }

        if (parsedUrl.hostname === 'resume') {
          app.whenReady().then(async () => {
            const recentDirs = loadRecentDirs();
            const openDir = recentDirs.length > 0 ? recentDirs[0] : null;
            await createResumeChatWindow(parsedUrl, openDir || undefined);
          });
          return;
        }

        // For non-bot URLs, continue with normal handling
        handleProtocolUrl(protocolUrl, parsedUrl);
      }

      // Only focus existing regular windows for non-bot/recipe URLs
      const regularWindows = getRegularWindows();
      if (regularWindows.length > 0) {
        const mainWindow = regularWindows[0];
        if (mainWindow.isMinimized()) {
          mainWindow.restore();
        }
        // A task host may have hidden the window without minimizing it.
        mainWindow.show();
        mainWindow.focus();
        if (openArchive) mainWindow.webContents.send('mpm-open-project', true);
      } else if (!protocolUrl) {
        app.whenReady().then(async () => {
          const recentDirs = loadRecentDirs();
          const openDir = recentDirs.length > 0 ? recentDirs[0] : null;
          await createChat(app, { dir: openDir || undefined });
        });
      }
    });
  }

  // Handle protocol URLs on Windows startup.
  const protocolUrl = process.argv.find(isDesktopLink);
  if (!protocolUrl) {
    // Let normal startup create the window and finish onboarding first.
    queueLaunchArchive(process.argv, app.isPackaged);
  } else {
    app.whenReady().then(async () => {
      let parsedUrl: URL;
      try {
        parsedUrl = new URL(protocolUrl);
      } catch (error) {
        log.warn('[Main] Ignoring invalid startup protocol URL:', errorMessage(error));
        return;
      }

      openUrlHandledLaunch = true;
      try {
        await handleProtocolUrl(protocolUrl, parsedUrl);
      } catch (error) {
        log.error('[Main] Failed to handle startup protocol URL:', errorMessage(error));
        if (BrowserWindow.getAllWindows().length === 0) {
          const { dirPath } = parseArgs();
          await createNewWindow(app, dirPath);
        }
      }
    });
  }

  return true;
}
