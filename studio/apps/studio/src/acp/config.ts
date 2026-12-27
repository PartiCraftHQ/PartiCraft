import { getAcpClient } from './acpConnection';
import { notifyProviderConfigurationChanged } from './providerAvailability';

export type ConfigReadValue = unknown;

export async function acpReadConfig(
  key: string,
  isSecret: boolean = false
): Promise<ConfigReadValue> {
  const client = await getAcpClient();
  const { value } = await client.particraft.configRead_unstable({ key, isSecret });
  if (value == null) {
    return null;
  }
  if (isSecret) {
    return { maskedValue: value as string };
  }
  return value;
}

export async function acpUpsertConfig(
  key: string,
  value: unknown,
  isSecret: boolean = false
): Promise<void> {
  const client = await getAcpClient();
  await client.particraft.configUpsert_unstable({ key, value, isSecret });
  notifyProviderConfigurationChanged();
}

export async function acpRemoveConfig(key: string, isSecret: boolean): Promise<void> {
  const client = await getAcpClient();
  await client.particraft.configRemove_unstable({ key, isSecret });
  notifyProviderConfigurationChanged();
}

export async function acpReadAllConfig(): Promise<Record<string, unknown>> {
  const client = await getAcpClient();
  const { config } = await client.particraft.configReadAll_unstable({});
  return config;
}
