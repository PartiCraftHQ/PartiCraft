import { useEffect, useState } from 'react';
import { notifyProviderConfigurationChanged, useProviderConfigurationRevision } from './providerAvailability';
import { getAcpClient } from './acpConnection';

export type AccountSummary = {
  name?: string;
  email?: string;
  plan?: string;
  planBadge?: string;
  planDetected?: boolean;
  apiKeyConfigured?: boolean;
  host?: string | null;
};

export type QuotaWindow = {
  seconds: 18000 | 604800;
  usedPercent: number;
  resetAt?: number;
};

export async function readProviderAccounts() {
  const client = await getAcpClient();
  const { accounts } = await client.connection.agent.request<{
    accounts: Record<string, AccountSummary>;
  }>('_particraft/unstable/providers/accounts', {});
  return accounts;
}

export function useProviderAccounts(enabled = true) {
  const revision = useProviderConfigurationRevision();
  const [accounts, setAccounts] = useState<Record<string, AccountSummary>>({});
  useEffect(() => {
    if (!enabled) return;
    let active = true;
    void readProviderAccounts()
      .then((next) => { if (active) setAccounts(next); })
      .catch(() => { if (active) setAccounts({}); });
    return () => { active = false; };
  }, [enabled, revision]);
  return enabled ? accounts : {};
}

export function codexPlanBadge(account?: AccountSummary) {
  return (account?.planBadge || account?.plan?.replace(/^ChatGPT\s+/i, '') || 'CODEX').toUpperCase();
}

export async function saveCodexPlanBadge(value: string) {
  const client = await getAcpClient();
  await client.connection.agent.request('_particraft/unstable/preferences/save', {
    values: [{ key: 'particraftCodexPlanBadge', value }],
  });
  notifyProviderConfigurationChanged();
}

export type SubscriptionUsage = {
  windows: QuotaWindow[];
  configured?: boolean;
  quotaSource?: 'remote' | 'local_ledger' | 'none';
  unavailableReason?: string;
  localWindows?: Array<{
    seconds: QuotaWindow['seconds'];
    totalTokens: number;
    uncachedInputTokens?: number;
    outputTokens?: number;
    requests?: number;
  }>;
};

export async function readSubscriptionUsage() {
  const client = await getAcpClient();
  return client.connection.agent.request<SubscriptionUsage>(
    '_particraft/unstable/providers/subscription-usage', {}
  );
}

export async function readQuotaWindows() {
  return (await readSubscriptionUsage()).windows;
}
