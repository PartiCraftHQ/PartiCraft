import { ipcMain, nativeTheme, powerSaveBlocker, shell } from 'electron';
import type { SettingKey, Settings } from '../../utils/settings';
import {
  isValidAccentColorPreset,
  isValidBusySendMode,
  isValidChatFontSizePx,
  isValidContrast,
  isValidCodeFontSize,
  isValidFontFamily,
  isValidChatWidthMode,
  isValidCodeFontFamily,
  isValidCompletionSoundMode,
  isValidGraphicsBackend,
  isValidHomePageBackground,
  isValidRenderQualityPreset,
  isValidSendKeyMode,
  isValidSurfaceRadiusStyle,
  isValidThemeSetting,
  isValidToastDurationMode,
  isValidToolCollapseMode,
  isValidUiDensity,
  isValidUiZoomPercent,
  isValidViewportBackdropPreset,
} from '../../utils/settings';
import { appConfig } from '../configuration';
import { broadcastGpuRenderSettings, getGpuRenderState } from '../gpuConfig';
import { dataRoot, runtimeRoot } from '../../tianix/bootstrap';
import {
  isNativeExecutionMode,
  readNativeExecutionMode,
  syncNativeExecutionMode,
} from '../../geometry/nativeExecutionSettings';
import {
  getConfiguredPartiCraftLocale,
  getSettings,
  isValidLanguageSetting,
  updateSettings,
  writeSettingsFile,
} from '../settings';
import { telemetryPulse } from '../telemetryPulse';
import {
  createTray,
  destroyTray,
  registerGlobalShortcuts,
  requireRegularRendererWindow,
  windowPowerSaveBlockers,
} from '../windows';

// Valid setting keys for runtime validation
const validSettingKeys: Set<string> = new Set([
  'showMenuBarIcon',
  'showDockIcon',
  'enableWakelock',
  'enableNotifications',
  'spellcheckEnabled',
  'native_execution_mode',
  'graphicsBackend',
  'renderQualityPreset',
  'preferHighPerformanceGpu',
  'externalAgent',
  'globalShortcut',
  'keyboardShortcuts',
  'theme',
  'useSystemTheme',
  'language',
  'responseStyle',
  'showPricing',
  'seenAnnouncementIds',
  'disableAutoDownload',
  'recentModels',
  'useLegacyAgentLoop',
  'uiZoomPercent',
  'appearanceContrast',
  'uiFontFamily',
  'codeFontSizePx',
  'chatFontSizePx',
  'codeFontFamily',
  'codeLigatures',
  'uiDensity',
  'chatWidthMode',
  'lockViewportWhiteBackground',
  'transparentSidebar',
  'reduceMotion',
  'sendKeyMode',
  'busySendMode',
  'toolCollapseMode',
  'codeWordWrap',
  'codeShowLineNumbers',
  'autoScrollStreaming',
  'globalCustomInstructions',
  'showTurnMetadata',
  'completionSoundMode',
  'toastDurationMode',
  'toastQuietMode',
  'accentColorPreset',
  'homePageBackground',
  'surfaceRadiusStyle',
  'viewportBackdropPreset',
]);

function applyNativeTheme(settings: Pick<Settings, 'theme' | 'useSystemTheme'>) {
  const source = settings.useSystemTheme
    ? 'system'
    : settings.theme === 'light' || settings.theme === 'paper'
      ? 'light'
      : 'dark';
  if (nativeTheme.themeSource !== source) nativeTheme.themeSource = source;
}

export function registerSettingsIpc() {
  applyNativeTheme(getSettings());

  ipcMain.handle('telemetry:get-enabled', async () => {
    await telemetryPulse.start();
    return telemetryPulse.getEnabled();
  });
  ipcMain.handle('telemetry:set-enabled', (event, enabled: boolean) => {
    requireRegularRendererWindow(event);
    return telemetryPulse.setEnabled(enabled);
  });

  ipcMain.handle('get-setting', (_event, key: SettingKey) => {
    const settings = getSettings();
    if (key === 'native_execution_mode') {
      const fallback = isNativeExecutionMode(settings.native_execution_mode)
        ? settings.native_execution_mode
        : 'auto';
      const mode = readNativeExecutionMode(runtimeRoot, fallback, dataRoot);
      syncNativeExecutionMode(runtimeRoot, mode, dataRoot);
      return mode;
    }
    return settings[key];
  });

  ipcMain.handle('set-setting', (_event, key: SettingKey, value: unknown) => {
    // Validate key at runtime to prevent prototype pollution
    if (!validSettingKeys.has(key)) {
      console.error(`Invalid setting key rejected: ${key}`);
      return;
    }

    if (key === 'language' && !isValidLanguageSetting(value)) {
      console.error(`Invalid language setting rejected: ${String(value)}`);
      return;
    }

    if (key === 'graphicsBackend' && !isValidGraphicsBackend(value)) {
      console.error(`Invalid graphicsBackend setting rejected: ${String(value)}`);
      return;
    }

    if (key === 'renderQualityPreset' && !isValidRenderQualityPreset(value)) {
      console.error(`Invalid renderQualityPreset setting rejected: ${String(value)}`);
      return;
    }

    if (key === 'preferHighPerformanceGpu' && typeof value !== 'boolean') {
      console.error(`Invalid preferHighPerformanceGpu setting rejected: ${String(value)}`);
      return;
    }

    if (key === 'theme' && !isValidThemeSetting(value)) {
      console.error(`Invalid theme setting rejected: ${String(value)}`);
      return;
    }

    if (key === 'uiZoomPercent' && !isValidUiZoomPercent(value)) {
      console.error(`Invalid uiZoomPercent setting rejected: ${String(value)}`);
      return;
    }

    if (key === 'appearanceContrast' && !isValidContrast(value)) return;
    if (key === 'uiFontFamily' && !isValidFontFamily(value)) return;
    if (key === 'codeFontSizePx' && !isValidCodeFontSize(value)) return;

    if (key === 'chatFontSizePx' && !isValidChatFontSizePx(value)) {
      console.error(`Invalid chatFontSizePx setting rejected: ${String(value)}`);
      return;
    }

    if (key === 'codeFontFamily' && !isValidCodeFontFamily(value)) {
      console.error(`Invalid codeFontFamily setting rejected: ${String(value)}`);
      return;
    }

    if (key === 'uiDensity' && !isValidUiDensity(value)) {
      console.error(`Invalid uiDensity setting rejected: ${String(value)}`);
      return;
    }

    if (key === 'chatWidthMode' && !isValidChatWidthMode(value)) {
      console.error(`Invalid chatWidthMode setting rejected: ${String(value)}`);
      return;
    }

    if (key === 'sendKeyMode' && !isValidSendKeyMode(value)) {
      console.error(`Invalid sendKeyMode setting rejected: ${String(value)}`);
      return;
    }

    if (key === 'busySendMode' && !isValidBusySendMode(value)) {
      console.error(`Invalid busySendMode setting rejected: ${String(value)}`);
      return;
    }

    if (key === 'toolCollapseMode' && !isValidToolCollapseMode(value)) {
      console.error(`Invalid toolCollapseMode setting rejected: ${String(value)}`);
      return;
    }

    if (key === 'completionSoundMode' && !isValidCompletionSoundMode(value)) {
      console.error(`Invalid completionSoundMode setting rejected: ${String(value)}`);
      return;
    }

    if (key === 'toastDurationMode' && !isValidToastDurationMode(value)) {
      console.error(`Invalid toastDurationMode setting rejected: ${String(value)}`);
      return;
    }

    if (key === 'accentColorPreset' && !isValidAccentColorPreset(value)) {
      console.error(`Invalid accentColorPreset setting rejected: ${String(value)}`);
      return;
    }

    if (key === 'homePageBackground' && !isValidHomePageBackground(value)) {
      console.error(`Invalid homePageBackground setting rejected: ${String(value)}`);
      return;
    }

    if (key === 'surfaceRadiusStyle' && !isValidSurfaceRadiusStyle(value)) {
      console.error(`Invalid surfaceRadiusStyle setting rejected: ${String(value)}`);
      return;
    }

    if (key === 'viewportBackdropPreset' && !isValidViewportBackdropPreset(value)) {
      console.error(`Invalid viewportBackdropPreset setting rejected: ${String(value)}`);
      return;
    }

    if (
      (key === 'codeLigatures' ||
        key === 'lockViewportWhiteBackground' ||
        key === 'transparentSidebar' ||
        key === 'reduceMotion' ||
        key === 'codeWordWrap' ||
        key === 'codeShowLineNumbers' ||
        key === 'autoScrollStreaming' ||
        key === 'showTurnMetadata' ||
        key === 'toastQuietMode') &&
      typeof value !== 'boolean'
    ) {
      console.error(`Invalid boolean setting '${key}' rejected: ${String(value)}`);
      return;
    }

    if (key === 'globalCustomInstructions' && typeof value !== 'string') {
      console.error(`Invalid globalCustomInstructions setting rejected: ${String(value)}`);
      return;
    }

    if (key === 'native_execution_mode') {
      if (!isNativeExecutionMode(value)) throw new Error('Invalid native execution mode.');
      syncNativeExecutionMode(runtimeRoot, value, dataRoot);
      return;
    }

    const settings = getSettings();
    // eslint-disable-next-line @typescript-eslint/no-explicit-any
    (settings as any)[key] = value;
    writeSettingsFile(settings);

    if (
      key === 'graphicsBackend' ||
      key === 'renderQualityPreset' ||
      key === 'preferHighPerformanceGpu'
    ) {
      broadcastGpuRenderSettings(getGpuRenderState(settings));
    }

    if (key === 'theme' || key === 'useSystemTheme') applyNativeTheme(settings);

    if (key === 'language') {
      const configuredLocale = getConfiguredPartiCraftLocale();
      appConfig.PARTICRAFT_LOCALE = configuredLocale;
    }

    // Re-register shortcuts if keyboard shortcuts changed
    if (key === 'keyboardShortcuts') {
      registerGlobalShortcuts();
    }
  });
}

export function registerDesktopSettingsIpc() {
  // Handle menu bar icon visibility
  ipcMain.handle('set-menu-bar-icon', async (_event, show: boolean) => {
    updateSettings((s) => {
      s.showMenuBarIcon = show;
    });

    if (show) {
      createTray();
    } else {
      destroyTray();
    }
    return true;
  });

  ipcMain.handle('get-menu-bar-icon-state', () => {
    try {
      const settings = getSettings();
      return settings.showMenuBarIcon ?? true;
    } catch (error) {
      console.error('Error getting menu bar icon state:', error);
      return true;
    }
  });

  // Preserve the Windows no-op responses of the public dock IPC channels.
  ipcMain.handle('set-dock-icon', async () => false);
  ipcMain.handle('get-dock-icon-state', () => true);

  // Handle opening system notifications preferences
  ipcMain.handle('open-notifications-settings', async () => {
    try {
      // Windows: Open notification settings in Settings app
      await shell.openExternal('ms-settings:notifications');
      return true;
    } catch (error) {
      console.error('Error opening notification settings:', error);
      return false;
    }
  });

  // Handle wakelock setting
  ipcMain.handle('set-wakelock', async (_event, enable: boolean) => {
    updateSettings((s) => {
      s.enableWakelock = enable;
    });

    // Stop all existing power save blockers when disabling the setting
    if (!enable) {
      for (const [windowId, blockerId] of windowPowerSaveBlockers.entries()) {
        try {
          powerSaveBlocker.stop(blockerId);
          console.log(
            `[Main] Stopped power save blocker ${blockerId} for window ${windowId} due to wakelock setting disabled`
          );
        } catch (error) {
          console.error(
            `[Main] Failed to stop power save blocker ${blockerId} for window ${windowId}:`,
            error
          );
        }
      }
      windowPowerSaveBlockers.clear();
    }

    return true;
  });

  ipcMain.handle('get-wakelock-state', () => {
    try {
      const settings = getSettings();
      return settings.enableWakelock ?? false;
    } catch (error) {
      console.error('Error getting wakelock state:', error);
      return false;
    }
  });

  ipcMain.handle('set-spellcheck', async (_event, enable: boolean) => {
    updateSettings((s) => {
      s.spellcheckEnabled = enable;
    });
    return true;
  });

  ipcMain.handle('get-spellcheck-state', () => {
    try {
      const settings = getSettings();
      return settings.spellcheckEnabled ?? true;
    } catch (error) {
      console.error('Error getting spellcheck state:', error);
      return true;
    }
  });
}
