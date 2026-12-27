import { fireEvent, render, screen, waitFor } from '@testing-library/react';
import { beforeEach, describe, expect, it, vi } from 'vitest';
import { IntlTestWrapper } from '../../i18n/test-utils';
import AgentLoopSettings from './AgentLoopSettings';

const mocks = vi.hoisted(() => ({
  read: vi.fn(),
  upsert: vi.fn(),
}));

vi.mock('../ConfigContext', () => ({
  useConfig: () => ({
    read: mocks.read,
    upsert: mocks.upsert,
  }),
}));

describe('AgentLoopSettings', () => {
  beforeEach(() => {
    vi.clearAllMocks();
    mocks.upsert.mockResolvedValue(undefined);
    mocks.read.mockImplementation(async (key: string) => {
      if (key === 'PARTICRAFT_MAX_TURNS') return 0;
      if (key === 'PARTICRAFT_AUTO_COMPACT_THRESHOLD') return 0.72;
      return undefined;
    });
  });

  it('preserves 0 and empty input as unlimited turns (0) on blur instead of forcing 1000', async () => {
    render(
      <IntlTestWrapper>
        <AgentLoopSettings />
      </IntlTestWrapper>
    );

    const turnsInput = await screen.findByLabelText(/Turns/i);
    await waitFor(() => expect(turnsInput).toHaveValue(0));

    // Blurring with 0 must persist 0, never rewrite to 1000 or 1.
    fireEvent.blur(turnsInput);
    await waitFor(() => expect(mocks.upsert).toHaveBeenCalledWith('PARTICRAFT_MAX_TURNS', 0, false));
    expect(turnsInput).toHaveValue(0);

    // Clearing the field and blurring must also persist 0 (unlimited), never 1000.
    mocks.upsert.mockClear();
    fireEvent.change(turnsInput, { target: { value: '' } });
    fireEvent.blur(turnsInput);
    await waitFor(() => expect(mocks.upsert).toHaveBeenCalledWith('PARTICRAFT_MAX_TURNS', 0, false));
    expect(turnsInput).toHaveValue(0);

    // Explicit positive turns remain supported.
    mocks.upsert.mockClear();
    fireEvent.change(turnsInput, { target: { value: '42' } });
    fireEvent.blur(turnsInput);
    await waitFor(() => expect(mocks.upsert).toHaveBeenCalledWith('PARTICRAFT_MAX_TURNS', 42, false));
    expect(turnsInput).toHaveValue(42);
  });

  it('defaults unset maxTurns to 0 instead of 1000', async () => {
    mocks.read.mockResolvedValue(undefined);

    render(
      <IntlTestWrapper>
        <AgentLoopSettings />
      </IntlTestWrapper>
    );

    const turnsInput = await screen.findByLabelText(/Turns/i);
    await waitFor(() => expect(turnsInput).toHaveValue(0));
  });

  it('configures token consumption alert toggle and threshold using PARTICRAFT_* keys only', async () => {
    mocks.read.mockResolvedValue(undefined);

    render(
      <IntlTestWrapper>
        <AgentLoopSettings />
      </IntlTestWrapper>
    );

    const thresholdInput = await screen.findByLabelText(/Token threshold/i);
    await waitFor(() => expect(thresholdInput).toHaveValue(300000));

    // Ensure only PARTICRAFT_* config keys are queried.
    const queriedKeys = mocks.read.mock.calls.map((args) => String(args[0]));
    expect(queriedKeys.every((key) => key.startsWith('PARTICRAFT_'))).toBe(true);

    // Updating and blurring persists PARTICRAFT_MAX_TURN_UNCACHED_INPUT_TOKENS clamped to bounds.
    fireEvent.change(thresholdInput, { target: { value: '500000' } });
    fireEvent.blur(thresholdInput);
    await waitFor(() =>
      expect(mocks.upsert).toHaveBeenCalledWith(
        'PARTICRAFT_MAX_TURN_UNCACHED_INPUT_TOKENS',
        500000,
        false
      )
    );

    // Toggling off persists PARTICRAFT_TOKEN_BUDGET_PROMPT_ENABLED = false and hides the threshold input.
    const alertToggle = screen.getByRole('checkbox', {
      name: /Enable Token consumption alert/i,
    });
    expect(alertToggle).toBeChecked();
    fireEvent.click(alertToggle);
    await waitFor(() =>
      expect(mocks.upsert).toHaveBeenCalledWith(
        'PARTICRAFT_TOKEN_BUDGET_PROMPT_ENABLED',
        false,
        false
      )
    );
    expect(screen.queryByLabelText(/Token threshold/i)).not.toBeInTheDocument();
  });
});
