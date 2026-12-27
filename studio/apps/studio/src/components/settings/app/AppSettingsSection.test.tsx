import { render, screen, waitFor } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { afterEach, beforeEach, expect, it, vi } from 'vitest';
import { IntlTestWrapper } from '../../../i18n/test-utils';
import AppSettingsSection from './AppSettingsSection';

vi.mock('../../Sidebar/ThemeSelector', () => ({ default: () => null }));
vi.mock('../../../utils/analytics', () => ({ trackSettingToggled: vi.fn() }));

beforeEach(() => {
  vi.stubGlobal('appConfig', { get: vi.fn() });
  vi.spyOn(window.electron, 'getSetting').mockImplementation(async (key) =>
    key === 'native_execution_mode' ? 'auto' : undefined
  );
  vi.spyOn(window.electron, 'setSetting').mockResolvedValue(undefined);
  Object.assign(window.electron, {
    getMenuBarIconState: vi.fn().mockResolvedValue(true),
    getWakelockState: vi.fn().mockResolvedValue(false),
  });
});

afterEach(() => {
  vi.restoreAllMocks();
  vi.unstubAllGlobals();
});

it('reads the persisted execution preference and applies the escape switch without reloading', async () => {
  render(<AppSettingsSection />, { wrapper: IntlTestWrapper });
  const trigger = await screen.findByRole('button', { name: 'Native CAD execution' });
  await userEvent.click(trigger);
  await userEvent.click(
    await screen.findByRole('menuitemradio', { name: 'Run in the view process' })
  );
  await waitFor(() =>
    expect(window.electron.setSetting).toHaveBeenCalledWith('native_execution_mode', 'inline')
  );
  expect(trigger).toHaveTextContent('Run in the view process');
  expect(window.electron.reloadApp).not.toHaveBeenCalled();
});

it('keeps the existing preference visible if saving fails', async () => {
  vi.mocked(window.electron.setSetting).mockRejectedValueOnce(new Error('Disk unavailable'));
  render(<AppSettingsSection />, { wrapper: IntlTestWrapper });
  const trigger = await screen.findByRole('button', { name: 'Native CAD execution' });
  await userEvent.click(trigger);
  await userEvent.click(
    await screen.findByRole('menuitemradio', { name: 'Run in the view process' })
  );
  expect(await screen.findByRole('alert')).toHaveTextContent(
    'The execution preference could not be saved.'
  );
  expect(trigger).toHaveTextContent('Automatic');
});
