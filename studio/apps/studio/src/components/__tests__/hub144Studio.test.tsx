import { afterEach, expect, it, vi } from 'vitest';
import { fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { readFileSync } from 'node:fs';
import { resolve } from 'node:path';
import { IntlTestWrapper } from '../../i18n/test-utils';
import { applyThemeTokens } from '../../theme/theme-tokens';
import {
  setUiAppearancePreferencesMemory,
  resetUiAppearancePreferencesForTests,
} from '../../utils/uiPreferences';
import { formatModelName } from '../settings/models/predefinedModelsUtils';
import { hiddenModels } from '../settings/models/modelVisibility';
import ModelsSection from '../settings/models/ModelsSection';
import { SubscriptionQuota } from '../Geometry/SubscriptionQuota';
import { readSubscriptionUsage } from '../../acp/providerAccounts';
import { Evidence } from '../Evidence';
import { ArchiveExportDialog } from '../../projects/ArchiveExportDialog';

vi.mock('../../acp/providerAccounts', async (importOriginal) => ({
  ...(await importOriginal<typeof import('../../acp/providerAccounts')>()),
  readSubscriptionUsage: vi.fn(),
  useProviderAccounts: () => ({
    chatgpt_codex: { email: 'engineer@example.org', plan: 'ChatGPT Pro' },
    custom: { apiKeyConfigured: true, host: 'api.example.org' },
  }),
}));
vi.mock('../../acp/providers', () => ({
  acpListSettingsProviderDetails: async () =>
    ['chatgpt_codex', 'custom'].map((name) => ({
      name,
      is_configured: true,
      is_available: true,
      metadata: { display_name: name, config_keys: [], known_models: [{ name: 'gpt-5.4' }] },
    })),
}));
vi.mock('../ModelAndProviderContext', () => ({ useModelAndProvider: () => ({}) }));
vi.mock('../settings/providers/modal/ProviderConfigurationModal', () => ({ default: () => null }));
vi.mock('../settings/providers/modal/subcomponents/forms/CustomProviderForm', () => ({
  default: () => null,
}));
vi.mock('../../acp/adapter/displayTool', () => ({
  receiptRefs: () => [{ kind: 'task_log' }, { kind: 'script_source' }],
}));
vi.mock('../../acp/evidence', () => ({
  available: () => false,
  evidenceVersion: () => 1,
  subscribeEvidence: () => () => {},
}));

afterEach(() => {
  vi.unstubAllGlobals();
  localStorage.removeItem('particraft.hiddenModels.chatgpt_codex');
  resetUiAppearancePreferencesForTests();
});

it.each([
  ['gpt-5.4', 'GPT-5.4'],
  ['gpt-5.3-codex', 'GPT-5.3 Codex'],
  ['gpt-6.3-astra', 'GPT-6.3 Astra'],
  ['claude-opus-4-6', 'Claude Opus 4.6'],
  ['claude-sonnet-4.6', 'Claude Sonnet 4.6'],
  ['gemini-4-carbon', 'Gemini 4 Carbon'],
  ['gemini-4-neon', 'Gemini 4 Neon'],
  ['gemini-4.1-pro', 'Gemini 4.1 Pro'],
  ['gemini-4-flash', 'Gemini 4 Flash'],
  ['deepseek-r1', 'DeepSeek R1'],
  ['deepseek-v3', 'DeepSeek V3'],
  ['o3', 'O3'],
  ['o4-mini', 'O4-mini'],
  ['test-vl-pro', 'Test VL PRO'],
])('formats %s as %s', (id, expected) => expect(formatModelName(id)).toBe(expected));

it('omits unviewable task logs and scripts', () => {
  const { container } = render(<Evidence id="test" value={{}} />, { wrapper: IntlTestWrapper });
  expect(container).toBeEmptyDOMElement();
});

it.each([
  [50, '50%', '0%', '0%'],
  [100, '100%', '0%', '0%'],
  [165, '100%', '65%', '16.25%'],
  [200, '100%', '100%', '25%'],
] as const)('applies contrast %i and shared sizes to both themes', (value, base, boost, border) => {
  setUiAppearancePreferencesMemory({
    appearanceContrast: value,
    chatFontSizePx: 18,
    uiFontFamily: 'Geist',
    codeFontFamily: 'local:Fira Code',
    codeFontSizePx: 15,
  });
  for (const theme of ['light', 'dark'] as const) {
    applyThemeTokens(theme);
    const prop = (key: string) => document.documentElement.style.getPropertyValue(key);
    expect(prop('--appearance-contrast-base')).toBe(base);
    expect(prop('--appearance-contrast-boost')).toBe(boost);
    expect(prop('--appearance-contrast-border-boost')).toBe(border);
    expect(prop('--color-text-primary')).toBe('var(--contrast-foreground)');
    expect(prop('--color-border-primary')).toContain('--appearance-contrast-border-boost');
    expect(prop('--font-sans')).toContain('Geist');
    expect(prop('--font-mono')).toContain('Fira Code');
    expect(prop('--pc-ui-font-size')).toBe('18px');
    expect(prop('--pc-chat-font-size')).toBe(prop('--pc-ui-font-size'));
    expect(prop('--pc-code-font-size')).toBe('15px');
  }
});

it('uses the entire collapsed rail hover state and scales navigation from the UI font', () => {
  const css = readFileSync(resolve(__dirname, '../../styles/main.css'), 'utf8');
  expect(css).toMatch(
    /:has\(\[data-nav-expanded='false'\]:hover, .pc-nav-header:hover\) .pc-rail-open \{ opacity: 1/
  );
  expect(css).toMatch(/\.pc-nav-item\s*\{[^}]*font-size: var\(--text-sm\)/);
  expect(css).toContain('--text-sm: calc(var(--pc-ui-font-size)');
  expect(css).toContain('::-webkit-scrollbar-button { display: none; height: 0; width: 0; }');
  expect(css).toContain('.pc-resizing-workspace :is(canvas, iframe, webview)');
});

it('renders account details and controls visibility per provider inside Settings', async () => {
  render(<ModelsSection setView={vi.fn()} />, { wrapper: IntlTestWrapper });
  expect(await screen.findByText('engineer@example.org')).toBeVisible();
  expect(screen.getByText('PRO')).toBeVisible();
  expect(screen.getByText(/API Key.*api.example.org/)).toBeVisible();
  expect(screen.queryByText('Switch models')).toBeNull();
  const account = within(screen.getByTestId('provider-card-chatgpt_codex').parentElement!);
  const summary = account.getByText('Models');
  expect(summary).toHaveClass('list-none', '[&::-webkit-details-marker]:hidden', 'inline-flex');
  expect(summary.querySelector('svg')).toHaveClass(
    'lucide-chevron-right',
    'group-open/models:rotate-90'
  );
  expect(summary.querySelector('span')).toHaveClass('font-mono', 'tabular-nums');
  expect(summary.closest('details')).toHaveClass('group/models');
  expect(summary.closest('details')).not.toHaveAttribute('open');
  fireEvent.click(summary);
  expect(summary.closest('details')).toHaveAttribute('open');
  expect(account.queryByText(/Ultra and Persistent tiers/)).toBeNull();
  const toggle = account.getByRole('switch', { name: 'GPT-5.4' });
  fireEvent.click(toggle);
  expect(hiddenModels('chatgpt_codex').has('gpt-5.4')).toBe(true);
  expect(hiddenModels('custom').size).toBe(0);
  fireEvent.click(toggle);
  expect(hiddenModels('chatgpt_codex').size).toBe(0);
});

it.each([true, false])('passes includeResults = %s through the export dialog', async (include) => {
  vi.stubGlobal(
    'ResizeObserver',
    class {
      observe() {}
      unobserve() {}
      disconnect() {}
    }
  );
  const save = vi.fn(async () => null);
  render(<ArchiveExportDialog onExport={save} onClose={vi.fn()} />, { wrapper: IntlTestWrapper });
  const checkbox = screen.getByRole('checkbox', { name: 'Include results' });
  const hint = screen.getByRole('button', { name: /Include 3D results/ });
  expect(hint.closest('label')).toBeNull();
  fireEvent.pointerMove(hint, { pointerType: 'mouse' });
  expect(await screen.findByRole('tooltip')).toHaveTextContent('without recomputing');
  fireEvent.click(hint);
  expect(checkbox).not.toBeChecked();
  if (include) fireEvent.click(checkbox);
  fireEvent.click(screen.getByRole('button', { name: 'Export' }));
  await waitFor(() => expect(save).toHaveBeenCalledWith(include));
});

it.each([true, false])('shows remaining weekly quota with 5-hour window = %s', async (both) => {
  vi.mocked(readSubscriptionUsage).mockResolvedValueOnce({ windows: [
    ...(both ? [{ seconds: 18000 as const, usedPercent: 75 }] : []),
    { seconds: 604800, usedPercent: 10, resetAt: 1900000000 },
  ] });
  render(<SubscriptionQuota />, { wrapper: IntlTestWrapper });
  expect(await screen.findByRole('progressbar', { name: 'Weekly quota' })).toHaveAttribute(
    'aria-valuenow',
    '90'
  );
  expect(screen.getByText('90%')).toBeVisible();
  expect(screen.getByText(/Resets/)).toBeVisible();
  expect(screen.getAllByRole('progressbar')).toHaveLength(both ? 2 : 1);
  if (both) expect(screen.getByText('25%')).toBeVisible();
  else expect(screen.queryByText('5-hour quota')).toBeNull();
});

it('shows measured local usage for both OAuth windows without inventing percentages', async () => {
  vi.mocked(readSubscriptionUsage).mockResolvedValueOnce({
    windows: [], configured: true, quotaSource: 'local_ledger',
    localWindows: [
      { seconds: 18000, totalTokens: 2100, requests: 1 },
      { seconds: 604800, totalTokens: 67400, requests: 16 },
    ],
  });
  render(<SubscriptionQuota />, { wrapper: IntlTestWrapper });
  const panel = await screen.findByTestId('subscription-quota');
  expect(panel).toHaveTextContent('5-hour window');
  expect(panel).toHaveTextContent('2,100 tokens · 1 request');
  expect(panel).toHaveTextContent('7-day window');
  expect(panel).toHaveTextContent('67,400 tokens · 16 requests');
  expect(panel).not.toHaveTextContent(/Direct OAuth/);
  expect(within(panel).queryByRole('progressbar')).toBeNull();
});

it('renders no quota placeholder for unsupported or signed-out accounts', async () => {
  vi.mocked(readSubscriptionUsage).mockResolvedValueOnce({ windows: [] });
  const { container } = render(<SubscriptionQuota />, { wrapper: IntlTestWrapper });
  await waitFor(() => expect(readSubscriptionUsage).toHaveBeenCalled());
  expect(container).toBeEmptyDOMElement();
});
