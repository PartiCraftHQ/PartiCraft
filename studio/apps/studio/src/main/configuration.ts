import * as crypto from 'crypto';
import { app } from 'electron';
import path from 'node:path';
import { pathToFileURL } from 'node:url';
import { localUnifiedSolver, preprocessingOnly, setupPreview } from '../tianix/bootstrap';
import { sanitizePartiCraftPathRoot } from '../utils/pathUtils';
import type { Settings } from '../utils/settings';

declare const MAIN_WINDOW_VITE_DEV_SERVER_URL: string;
declare const MAIN_WINDOW_VITE_NAME: string;

export function getAppUrl(): URL {
  return MAIN_WINDOW_VITE_DEV_SERVER_URL
    ? new URL(MAIN_WINDOW_VITE_DEV_SERVER_URL)
    : pathToFileURL(path.join(__dirname, `../renderer/${MAIN_WINDOW_VITE_NAME}/index.html`));
}

// Parse command line arguments
export const parseArgs = () => {
  const envWorkingDir = process.env.PARTICRAFT_WORKING_DIR?.trim() || null;
  if (setupPreview) return { dirPath: envWorkingDir };
  let dirPath = null;

  // Remove first two elements in dev mode (electron and script path)
  const args = !dirPath && app.isPackaged ? process.argv : process.argv.slice(2);
  for (let i = 0; i < args.length; i++) {
    if (args[i] === '--dir' && i + 1 < args.length) {
      dirPath = args[i + 1];
      break;
    }
  }

  if (!dirPath && envWorkingDir) {
    dirPath = envWorkingDir;
  }

  if (!dirPath && process.stdin.isTTY) {
    try {
      const cwd = process.cwd();
      if (path.parse(cwd).root !== cwd) {
        dirPath = cwd;
      }
    } catch {
      // cwd unavailable; fall through to recentDirs
    }
  }

  return { dirPath };
};

interface BundledConfig {
  defaultProvider?: string;
  defaultModel?: string;
  predefinedModels?: string;
  version?: string;
}

const getBundledConfig = (): BundledConfig => {
  //{env-macro-start}//
  //needed when PartiCraft is bundled for a specific provider
  //{env-macro-end}//
  return {
    defaultProvider: process.env.PARTICRAFT_DEFAULT_PROVIDER,
    defaultModel: process.env.PARTICRAFT_DEFAULT_MODEL,
    predefinedModels: process.env.PARTICRAFT_PREDEFINED_MODELS,
    version: app.getVersion(),
  };
};

export const { defaultProvider, defaultModel, predefinedModels, version } = getBundledConfig();

export const GENERATED_SECRET = crypto.randomBytes(32).toString('hex');

export interface ExternalBackend {
  source: 'env' | 'settings';
  url: string;
  secret: string;
  certFingerprint?: string;
  workingDir?: string;
}

const getExternalBackendUrlFromEnv = (): string | null => {
  if (!process.env.PARTICRAFT_EXTERNAL_BACKEND) {
    return null;
  }

  const configuredUrl = process.env.PARTICRAFT_EXTERNAL_BACKEND_URL?.trim();
  if (configuredUrl) {
    return configuredUrl;
  }

  return `http://127.0.0.1:${process.env.PARTICRAFT_PORT || '3000'}`;
};

const getExternalBackendFromEnv = (): ExternalBackend | null => {
  const url = getExternalBackendUrlFromEnv();
  if (!url) {
    return null;
  }

  const secret = process.env.PARTICRAFT_SERVER_SECRET_KEY;
  if (!secret) {
    throw new Error(
      'PARTICRAFT_SERVER_SECRET_KEY must be set when using an external backend. ' +
        'Set it to the same value on both the server and the desktop client.'
    );
  }

  return {
    source: 'env',
    url,
    secret,
  };
};

const getServerSecret = (settings: Settings): string => {
  if (settings.externalAgent?.enabled && settings.externalAgent.secret) {
    return settings.externalAgent.secret;
  }
  return GENERATED_SECRET;
};

export const getActiveExternalBackend = (settings: Settings): ExternalBackend | null => {
  const envBackend = getExternalBackendFromEnv();
  if (envBackend) {
    return {
      ...envBackend,
      workingDir: settings.externalAgent?.workingDir,
    };
  }

  if (settings.externalAgent?.enabled && settings.externalAgent.url) {
    return {
      source: 'settings',
      url: settings.externalAgent.url,
      secret: getServerSecret(settings),
      certFingerprint: settings.externalAgent.certFingerprint,
      workingDir: settings.externalAgent.workingDir,
    };
  }

  return null;
};

export const getExternalBackendForCsp = (settings: Settings) => {
  const envUrl = getExternalBackendUrlFromEnv();
  if (!envUrl) {
    return settings.externalAgent;
  }

  return {
    ...settings.externalAgent,
    enabled: true,
    url: envUrl,
  };
};

const resolvedPathRoot = sanitizePartiCraftPathRoot(process.env);
const resolvedWorkingDir = process.env.PARTICRAFT_WORKING_DIR || '';
const resolvedLocale = process.env.PARTICRAFT_LOCALE || undefined;

export let appConfig = {
  PARTICRAFT_EDITION: preprocessingOnly ? 'preprocessing' : 'full',
  PARTICRAFT_LOCAL_SOLVER: localUnifiedSolver ? 'mpm.unified.implicit' : undefined,
  get TIANIX_SOLVER_URL() {
    return process.env.SOLVER_API_URL;
  },
  TIANIX_SOLVER_KEY: process.env.SOLVER_API_KEY,
  PARTICRAFT_VERSION: app.getVersion(),
  PARTICRAFT_DEFAULT_PROVIDER: defaultProvider,
  PARTICRAFT_DEFAULT_MODEL: defaultModel,
  PARTICRAFT_FILE_SECRET_STORAGE: process.env.PARTICRAFT_DISABLE_KEYRING !== undefined,
  PARTICRAFT_PREDEFINED_MODELS: predefinedModels,
  PARTICRAFT_PATH_ROOT: resolvedPathRoot,
  PARTICRAFT_WORKING_DIR: resolvedWorkingDir,
  PARTICRAFT_EXTERNAL_BACKEND: false,
  PARTICRAFT_EXTERNAL_BACKEND_URL: '',
  PARTICRAFT_EXTERNAL_BACKEND_SOURCE: '',
  PARTICRAFT_LOCALE: resolvedLocale,
  PARTICRAFT_ALLOWLIST_WARNING: process.env.PARTICRAFT_ALLOWLIST_WARNING === 'true',
  PARTICRAFT_REUSE_VAR_PARTICLE_BUFFER: process.env.PARTICRAFT_REUSE_VAR_PARTICLE_BUFFER,
};
