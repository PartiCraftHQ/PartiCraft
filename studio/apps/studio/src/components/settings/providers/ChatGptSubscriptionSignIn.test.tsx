import { fireEvent, render, screen, waitFor } from '@testing-library/react';
import { expect, it, vi } from 'vitest';
import { getAcpClient } from '../../../acp/acpConnection';
import { readQuotaWindows, readSubscriptionUsage } from '../../../acp/providerAccounts';
import { IntlTestWrapper } from '../../../i18n/test-utils';
import ChatGptSubscriptionSignIn from './ChatGptSubscriptionSignIn';

vi.mock('../../../acp/acpConnection', () => ({ getAcpClient: vi.fn() }));

function mockAgent(request: ReturnType<typeof vi.fn>) {
  vi.mocked(getAcpClient).mockResolvedValue({
    connection: { agent: { request } },
  } as unknown as Awaited<ReturnType<typeof getAcpClient>>);
}

it('refreshes the connected account after a manual subscription label is saved', async () => {
  const account = { email: 'user@example.org', planDetected: false, planBadge: 'CODEX' };
  const request = vi.fn()
    .mockResolvedValueOnce({ accounts: { chatgpt_codex: account } })
    .mockResolvedValueOnce({})
    .mockResolvedValueOnce({ accounts: { chatgpt_codex: { ...account, planBadge: 'PLUS' } } });
  mockAgent(request);
  render(<ChatGptSubscriptionSignIn configured onSignedIn={vi.fn()} />, { wrapper: IntlTestWrapper });
  expect(await screen.findByText('user@example.org')).toBeVisible();
  const plus = screen.getByRole('button', { name: 'PLUS' });
  fireEvent.click(plus);
  await waitFor(() => expect(plus).toHaveAttribute('aria-pressed', 'true'));
  expect(request).toHaveBeenCalledWith('_particraft/unstable/preferences/save', {
    values: [{ key: 'particraftCodexPlanBadge', value: 'PLUS' }],
  });
  expect(request).toHaveBeenLastCalledWith('_particraft/unstable/providers/accounts', {});
});

it('displays a detected plan without a manual selector', async () => {
  mockAgent(vi.fn().mockResolvedValue({
    accounts: { chatgpt_codex: { name: 'Engineer', plan: 'ChatGPT Team', planDetected: true } },
  }));
  render(<ChatGptSubscriptionSignIn configured onSignedIn={vi.fn()} />, { wrapper: IntlTestWrapper });
  expect(await screen.findByText('TEAM')).toBeVisible();
  expect(screen.queryByRole('button', { name: 'PLUS' })).toBeNull();
});

it('accepts a quota response containing only windows', async () => {
  const windows = [{ seconds: 604800, usedPercent: 25 }];
  mockAgent(vi.fn().mockResolvedValue({ windows }));
  expect(await readSubscriptionUsage()).toEqual({ windows });
  expect(await readQuotaWindows()).toEqual(windows);
});
