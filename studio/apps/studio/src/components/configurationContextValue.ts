import { createContext } from 'react';
import type { ExtensionConfig } from '../types/extensions';
import type { ProviderDetails } from '../types/providers';

export type FixedExtensionEntry = ExtensionConfig & {
  enabled: boolean;
  configKey?: string;
  extensionKey?: string;
};

export type ConfigMap = Record<string, unknown>;

export interface ConfigContextType {
  config: ConfigMap;
  providersList: ProviderDetails[];
  extensionsList: FixedExtensionEntry[];
  extensionWarnings: string[];
  upsert: (key: string, value: unknown, is_secret: boolean) => Promise<void>;
  read: (key: string, is_secret: boolean, options?: { throwOnError?: boolean }) => Promise<unknown>;
  remove: (key: string, is_secret: boolean) => Promise<void>;
  addExtension: (name: string, config: ExtensionConfig, enabled: boolean) => Promise<void>;
  setExtensionEnabled: (configKey: string, enabled: boolean) => Promise<void>;
  removeExtension: (name: string) => Promise<void>;
  getProviders: (b: boolean) => Promise<ProviderDetails[]>;
  getExtensions: (b: boolean) => Promise<FixedExtensionEntry[]>;
}

// Keep the context identity outside the refreshable Provider/hook module. An
// existing provider and a refreshed consumer must use the same context object.
export const ConfigContext = createContext<ConfigContextType | undefined>(undefined);
