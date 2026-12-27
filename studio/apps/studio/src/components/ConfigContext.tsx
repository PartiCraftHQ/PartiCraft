import React, { useContext, useState, useEffect, useMemo, useCallback } from 'react';
import { acpReadAllConfig, acpReadConfig, acpRemoveConfig, acpUpsertConfig } from '../acp/config';
import { acpListProviderDetails } from '../acp/providers';
import {
  getConfiguredExtensions,
  addConfigExtension,
  removeConfigExtension,
  setConfigExtensionEnabled,
} from '../acp/extensions';
import { pruneDeprecatedBundledExtensions, syncBundledExtensions } from './settings/extensions';
import { nameToKey } from './settings/extensions/utils';
import type { ExtensionConfig } from '../types/extensions';
import type { ProviderDetails } from '../types/providers';
import {
  ConfigContext,
  type ConfigMap,
  type FixedExtensionEntry,
} from './configurationContextValue';

export type { ExtensionConfig } from '../types/extensions';
export type { FixedExtensionEntry } from './configurationContextValue';

interface ConfigProviderProps {
  children: React.ReactNode;
}

export const ConfigProvider: React.FC<ConfigProviderProps> = ({ children }) => {
  const [config, setConfig] = useState<ConfigMap>({});
  const [providersList, setProvidersList] = useState<ProviderDetails[]>([]);
  const [extensionsList, setExtensionsList] = useState<FixedExtensionEntry[]>([]);
  const [extensionWarnings, setExtensionWarnings] = useState<string[]>([]);

  // Ref to access providersList in getProviders without recreating the callback
  const providersListRef = React.useRef<ProviderDetails[]>(providersList);
  providersListRef.current = providersList;

  const reloadConfig = useCallback(async () => {
    const config = await acpReadAllConfig();
    setConfig(config);
  }, []);

  const upsert = useCallback(
    async (key: string, value: unknown, isSecret: boolean = false) => {
      await acpUpsertConfig(key, value, isSecret);
      await reloadConfig();
    },
    [reloadConfig]
  );

  const read = useCallback(
    async (key: string, is_secret: boolean = false, options?: { throwOnError?: boolean }) => {
      try {
        return await acpReadConfig(key, is_secret);
      } catch (error) {
        if (options?.throwOnError) {
          throw error;
        }
        return null;
      }
    },
    []
  );

  const remove = useCallback(
    async (key: string, is_secret: boolean) => {
      await acpRemoveConfig(key, is_secret);
      await reloadConfig();
    },
    [reloadConfig]
  );

  const refreshExtensions = useCallback(async () => {
    const { extensions, warnings } = await getConfiguredExtensions();
    setExtensionsList(extensions);
    setExtensionWarnings(warnings || []);
    return extensions;
  }, []);

  const addExtension = useCallback(
    async (_name: string, config: ExtensionConfig, enabled: boolean) => {
      await addConfigExtension(config, enabled);
      await reloadConfig();
      // Refresh extensions list after successful addition
      await refreshExtensions();
    },
    [reloadConfig, refreshExtensions]
  );

  const removeExtension = useCallback(
    async (name: string) => {
      const entry = extensionsList.find((ext) => ext.name === name);
      await removeConfigExtension(entry?.configKey ?? nameToKey(name));
      await reloadConfig();
      // Refresh extensions list after successful removal
      await refreshExtensions();
    },
    [extensionsList, reloadConfig, refreshExtensions]
  );

  const getExtensions = useCallback(
    async (forceRefresh = false): Promise<FixedExtensionEntry[]> => {
      if (forceRefresh || extensionsList.length === 0) {
        return await refreshExtensions();
      }
      return extensionsList;
    },
    [extensionsList, refreshExtensions]
  );

  const setExtensionEnabled = useCallback(
    async (configKey: string, enabled: boolean) => {
      await setConfigExtensionEnabled(configKey, enabled);
      await reloadConfig();
      await refreshExtensions();
    },
    [reloadConfig, refreshExtensions]
  );

  const getProviders = useCallback(async (forceRefresh = false): Promise<ProviderDetails[]> => {
    if (forceRefresh || providersListRef.current.length === 0) {
      try {
        const providersData = await acpListProviderDetails();
        providersListRef.current = providersData;
        setProvidersList(providersData);
        return providersData;
      } catch (error) {
        console.error('Failed to fetch providers:', error);
        return providersListRef.current;
      }
    }
    return providersListRef.current;
  }, []);

  useEffect(() => {
    // Load all configuration data and providers on mount
    (async () => {
      // Load config
      const configResponse = await acpReadAllConfig();
      setConfig(configResponse);

      // Load providers
      try {
        const providersData = await acpListProviderDetails();
        providersListRef.current = providersData;
        setProvidersList(providersData);
      } catch (error) {
        console.error('Failed to load providers:', error);
        setProvidersList([]);
      }

      // Load extensions
      try {
        const extensionsResponse = await getConfiguredExtensions();
        let extensions = extensionsResponse.extensions;

        // The independent agent attaches Studio's built-in tools when a session starts.
        if (window.appConfig?.get('PARTICRAFT_INDEPENDENT_AGENT') !== true) {
          const addExtensionForSync = async (
            _name: string,
            config: ExtensionConfig,
            enabled: boolean
          ) => {
            await addConfigExtension(config, enabled);
          };
          const removeExtensionForSync = async (configKey: string) => {
            await removeConfigExtension(configKey);
          };
          extensions = await pruneDeprecatedBundledExtensions(extensions, removeExtensionForSync);
          await syncBundledExtensions(extensions, addExtensionForSync);
          const refreshedResponse = await getConfiguredExtensions();
          extensions = refreshedResponse.extensions;
        }

        setExtensionsList(extensions);
        setExtensionWarnings(extensionsResponse.warnings || []);
      } catch (error) {
        console.error('Failed to load extensions:', error);
      }
    })();
  }, []);

  const contextValue = useMemo(() => {
    return {
      config,
      providersList,
      extensionsList,
      extensionWarnings,
      upsert,
      read,
      remove,
      addExtension,
      removeExtension,
      setExtensionEnabled,
      getProviders,
      getExtensions,
    };
  }, [
    config,
    providersList,
    extensionsList,
    extensionWarnings,
    upsert,
    read,
    remove,
    addExtension,
    removeExtension,
    setExtensionEnabled,
    getProviders,
    getExtensions,
  ]);

  return <ConfigContext.Provider value={contextValue}>{children}</ConfigContext.Provider>;
};

export const useConfig = () => {
  const context = useContext(ConfigContext);
  if (context === undefined) {
    throw new Error('useConfig must be used within a ConfigProvider');
  }
  return context;
};
