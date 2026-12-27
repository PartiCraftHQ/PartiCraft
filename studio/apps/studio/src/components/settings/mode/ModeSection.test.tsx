import { act, fireEvent, render, screen } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { beforeEach, expect, it, vi } from 'vitest';
import { ModeSection } from './ModeSection';
import { allAgentModes, ModeSelectionItem } from './ModeSelectionItem';

let upsert: ReturnType<typeof vi.fn>;
let config: Record<string, string>;

beforeEach(() => {
  upsert = vi.fn().mockResolvedValue(undefined);
  config = { PARTICRAFT_MODE: 'auto' };
});

vi.mock('../../ConfigContext', () => ({
  useConfig: () => ({ config, upsert }),
}));

vi.mock('../../../i18n', () => ({
  defineMessages: (messages: unknown) => messages,
  useIntl: () => ({
    formatMessage: ({ defaultMessage }: { defaultMessage: string }) => defaultMessage,
  }),
}));

it('saves once per changed mode across radio, row, text, indicator and keyboard activation', async () => {
  const user = userEvent.setup();
  render(<ModeSection />);
  const [auto, manual, smart, chat] = screen.getAllByRole('radio');

  await user.click(smart);
  expect(upsert).toHaveBeenCalledTimes(1);
  await user.click(smart);
  await user.click(screen.getByText('Smart'));
  expect(upsert).toHaveBeenCalledTimes(1);

  await user.click(screen.getByText('Manual'));
  await user.click(screen.getByText(/Engage with/));
  await user.click(auto.nextElementSibling!);
  await user.click(smart.closest('label')!);
  expect(smart).toHaveAccessibleName('Smart');
  expect(smart).toHaveAccessibleDescription(/^Intelligently/);
  expect(smart).toHaveFocus();
  await user.keyboard('{ArrowRight}');
  expect(chat).toHaveFocus();
  await user.keyboard(' ');
  manual.focus();
  await user.keyboard(' ');
  expect(manual).toBeChecked();
  expect(upsert.mock.calls).toEqual(
    ['smart_approve', 'approve', 'chat', 'auto', 'smart_approve', 'chat', 'approve'].map((mode) => [
      'PARTICRAFT_MODE',
      mode,
      false,
    ])
  );
});

it('allows retry when the owner keeps the previous mode after a failed save', async () => {
  const user = userEvent.setup();
  const change = vi.fn();
  render(
    <ModeSelectionItem
      currentMode="auto"
      mode={allAgentModes[1]}
      showDescription={false}
      handleModeChange={change}
    />
  );
  const radio = screen.getByRole('radio');
  await user.click(radio);
  expect(radio).not.toBeChecked();
  await user.click(radio);
  expect(change.mock.calls).toEqual([['approve'], ['approve']]);
});

function holdSave() {
  let resolve!: () => void;
  let reject!: (error: Error) => void;
  const save = new Promise<void>((ok, fail) => {
    resolve = ok;
    reject = fail;
  });
  upsert.mockReturnValueOnce(save);
  return {
    succeed: () => act(async () => resolve()),
    fail: () => act(async () => reject(new Error('save failed'))),
  };
}

const writes = () => upsert.mock.calls.map(([, value]) => value);

it('queues the return to Chat only before Smart finishes and ignores its stale readback', async () => {
  const user = userEvent.setup();
  config = { PARTICRAFT_MODE: 'chat' };
  const first = holdSave();
  const last = holdSave();
  const view = render(<ModeSection />);
  await user.click(screen.getByText('Smart'));
  expect(screen.getByRole('radio', { checked: true })).toHaveAttribute('value', 'smart_approve');
  await user.click(screen.getByText('Chat only'));
  await user.click(screen.getByText('Chat only'));
  expect(writes()).toEqual(['smart_approve']);
  expect(screen.getByRole('radio', { checked: true })).toHaveAttribute('value', 'chat');
  await first.succeed();
  expect(writes()).toEqual(['smart_approve', 'chat']);
  config = { PARTICRAFT_MODE: 'smart_approve' };
  view.rerender(<ModeSection />);
  expect(screen.getByRole('radio', { checked: true })).toHaveAttribute('value', 'chat');
  await last.succeed();
  expect(screen.getByRole('radio', { checked: true })).toHaveAttribute('value', 'chat');
  config = { PARTICRAFT_MODE: 'chat' };
  view.rerender(<ModeSection />);
  config = { PARTICRAFT_MODE: 'approve' };
  view.rerender(<ModeSection />);
  expect(screen.getByRole('radio', { checked: true })).toHaveAttribute('value', 'approve');
});

it('does not mistake the initial Chat value for a fresh acknowledgement of the return', async () => {
  config = { PARTICRAFT_MODE: 'chat' };
  const first = holdSave();
  const view = render(<ModeSection />);
  fireEvent.click(screen.getByText('Smart'));
  fireEvent.click(screen.getByText('Chat only'));
  await first.succeed();
  expect(writes()).toEqual(['smart_approve', 'chat']);
  config = { PARTICRAFT_MODE: 'smart_approve' };
  view.rerender(<ModeSection />);
  expect(screen.getByRole('radio', { checked: true })).toHaveAttribute('value', 'chat');
});

it('serializes rapid choices and continues after an intermediate rejection', async () => {
  const first = holdSave();
  const middle = holdSave();
  const last = holdSave();
  render(<ModeSection />);
  const [, manual, smart, chat] = screen.getAllByRole('radio');
  fireEvent.click(manual);
  fireEvent.click(smart);
  fireEvent.click(chat);
  expect(writes()).toEqual(['approve']);
  expect(chat).toBeChecked();
  await first.succeed();
  expect(writes()).toEqual(['approve', 'smart_approve']);
  await middle.fail();
  expect(writes()).toEqual(['approve', 'smart_approve', 'chat']);
  expect(chat).toBeChecked();
  expect(screen.getByRole('alert')).toHaveTextContent('Failed to save');
  await last.succeed();
  expect(chat).toBeChecked();
  expect(screen.queryByRole('alert')).toBeNull();
});

it('rolls back only the failed last choice and lets the user retry it', async () => {
  const first = holdSave();
  const last = holdSave();
  render(<ModeSection />);
  const [, manual, smart] = screen.getAllByRole('radio');
  fireEvent.click(manual);
  fireEvent.click(smart);
  await first.succeed();
  await last.fail();
  expect(manual).toBeChecked();
  expect(screen.getByRole('alert')).toHaveTextContent('Failed to save');
  expect(writes()).toEqual(['approve', 'smart_approve']);
  await userEvent.setup().click(smart);
  expect(smart).toBeChecked();
  expect(writes()).toEqual(['approve', 'smart_approve', 'smart_approve']);
  expect(screen.queryByRole('alert')).toBeNull();
});

it('saves an explicit return even if the first request fails', async () => {
  const first = holdSave();
  const last = holdSave();
  render(<ModeSection />);
  fireEvent.click(screen.getByText('Manual'));
  fireEvent.click(screen.getByText('Autonomous'));
  await first.fail();
  expect(writes()).toEqual(['approve', 'auto']);
  expect(screen.getByRole('alert')).toHaveTextContent('Manual');
  await last.succeed();
  expect(screen.queryByRole('alert')).toBeNull();
  expect(screen.getByRole('radio', { checked: true })).toHaveAttribute('value', 'auto');
});

it('orders new choices after pending saves across settings close and reopen', async () => {
  const first = holdSave();
  const second = holdSave();
  const view = render(<ModeSection />);
  fireEvent.click(screen.getByText('Manual'));
  fireEvent.click(screen.getByText('Smart'));
  view.unmount();
  render(<ModeSection />);
  expect(screen.getByRole('radio', { checked: true })).toHaveAttribute('value', 'smart_approve');
  fireEvent.click(screen.getByText('Autonomous'));
  expect(writes()).toEqual(['approve']);
  await first.succeed();
  expect(writes()).toEqual(['approve', 'smart_approve']);
  await second.succeed();
  expect(writes()).toEqual(['approve', 'smart_approve', 'auto']);
  expect(screen.getByRole('radio', { checked: true })).toHaveAttribute('value', 'auto');
});

it('uses the latest provider value when saves finished while settings were closed', async () => {
  const first = holdSave();
  const view = render(<ModeSection />);
  fireEvent.click(screen.getByText('Smart'));
  fireEvent.click(screen.getByText('Chat only'));
  view.unmount();
  await first.succeed();
  config = { PARTICRAFT_MODE: 'approve' };
  render(<ModeSection />);
  expect(screen.getByRole('radio', { checked: true })).toHaveAttribute('value', 'approve');
  expect(writes()).toEqual(['smart_approve', 'chat']);
});
