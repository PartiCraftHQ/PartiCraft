import { app } from 'electron';
import fsSync from 'node:fs';
import path from 'node:path';
import type { Settings } from '../utils/settings';
import {
  defaultSettings,
  normalizeGpuRenderPreferences,
  normalizeUiAndChatPreferences,
} from '../utils/settings';

// Settings management
export function getSettingsFilePath(): string {
  return path.join(app.getPath('userData'), 'settings.json');
}
export const SETTINGS_FILE = path.join(app.getPath('userData'), 'settings.json');
export const STARTUP_LOGS_DIR = path.join(app.getPath('userData'), 'logs', 'startup');
const validLanguageSettings = new Set<Settings['language']>([
  'system',
  'en',
  'es',
  'fr',
  'de',
  'it',
  'pt',
  'id',
  'ms',
  'vi',
  'hi',
  'ja',
  'ko',
  'ru',
  'tr',
  'zh-CN',
  'zh-TW',
]);

export function isValidLanguageSetting(value: unknown): value is Settings['language'] {
  return typeof value === 'string' && validLanguageSettings.has(value as Settings['language']);
}

export function writeSettingsFile(settings: Settings): void {
  const target = getSettingsFilePath();
  const dir = path.dirname(target);
  fsSync.mkdirSync(dir, { recursive: true });
  const content = JSON.stringify(settings, null, 2);
  const tmpPath = `${target}.${process.pid}.${Date.now()}.tmp`;
  try {
    fsSync.writeFileSync(tmpPath, content, 'utf8');
    fsSync.renameSync(tmpPath, target);
  } catch {
    try {
      if (fsSync.existsSync(tmpPath)) fsSync.unlinkSync(tmpPath);
    } catch {
      // ignore cleanup error
    }
    fsSync.writeFileSync(target, content, 'utf8');
  }
}

export function getSettings(): Settings {
  const settingsFile = getSettingsFilePath();
  if (fsSync.existsSync(settingsFile)) {
    let stored: Partial<Settings>;
    try {
      const data = fsSync.readFileSync(settingsFile, 'utf8');
      const parsed = JSON.parse(data) as unknown;
      if (!parsed || typeof parsed !== 'object' || Array.isArray(parsed)) {
        return defaultSettings;
      }
      stored = parsed as Partial<Settings>;
    } catch (err) {
      console.error('Failed to read settings.json, using defaults:', err);
      return defaultSettings;
    }
    const gpuPrefs = normalizeGpuRenderPreferences(stored);
    const uiPrefs = normalizeUiAndChatPreferences(stored);
    return {
      ...defaultSettings,
      ...stored,
      ...gpuPrefs,
      ...uiPrefs,
      externalAgent: {
        ...defaultSettings.externalAgent,
        ...(stored.externalAgent ?? {}),
      },
      keyboardShortcuts: {
        ...defaultSettings.keyboardShortcuts,
        ...(stored.keyboardShortcuts ?? {}),
      },
    };
  }
  return defaultSettings;
}

export function updateSettings(modifier: (settings: Settings) => void): void {
  const settings = getSettings();
  modifier(settings);
  writeSettingsFile(settings);
}

export function getConfiguredPartiCraftLocale(): string | undefined {
  const language = getSettings().language;
  if (isValidLanguageSetting(language) && language !== 'system') {
    return language;
  }

  if (process.env.PARTICRAFT_LOCALE) {
    return process.env.PARTICRAFT_LOCALE;
  }

  try {
    if (!app.isReady()) return undefined;
    return app.getPreferredSystemLanguages?.()[0] || app.getSystemLocale() || undefined;
  } catch {
    return undefined;
  }
}
