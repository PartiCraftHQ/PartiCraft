import { render, screen, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { afterAll, beforeAll, describe, expect, it, vi } from 'vitest';
import type { MessageUsage } from '../types/message';
import { IntlTestWrapper } from '../i18n/test-utils';
import MessageUsageStats from './MessageUsageStats';

// Radix Tooltip positioning (floating-ui) needs ResizeObserver, which jsdom lacks.
class ResizeObserverStub {
  observe() {}
  unobserve() {}
  disconnect() {}
}

beforeAll(() => {
  vi.stubGlobal('ResizeObserver', ResizeObserverStub);
});

afterAll(() => {
  vi.unstubAllGlobals();
});

const FULL_USAGE: MessageUsage = {
  inputTokens: 1200,
  outputTokens: 340,
  totalTokens: 1540,
  cacheReadTokens: 800,
  cacheWriteTokens: 100,
  cost: 0.0123,
  costSource: 'estimated',
  elapsedMs: 4200,
  timeToFirstTokenMs: 840,
  isCompaction: false,
};

function renderUsage(usage: MessageUsage) {
  return render(<MessageUsageStats usage={usage} />, { wrapper: IntlTestWrapper });
}

describe('MessageUsageStats', () => {
  it('keeps the chip compact with request time and tokens', () => {
    renderUsage(FULL_USAGE);

    expect(screen.getByText('4.2s')).toBeInTheDocument();
    expect(screen.queryByText('81.0 tok/s')).not.toBeInTheDocument();
    expect(screen.queryByText('~$0.012')).not.toBeInTheDocument();
    expect(screen.getByText('1.5k tok')).toBeInTheDocument();
  });

  it('keeps provider-reported cost in the detail tooltip', async () => {
    const user = userEvent.setup();
    renderUsage({ ...FULL_USAGE, costSource: 'provider_reported' });
    await user.hover(screen.getByRole('button', { name: 'Message usage and timing' }));
    const tooltip = within(await screen.findByRole('tooltip'));
    expect(tooltip.getByText('$0.012')).toBeInTheDocument();
    expect(tooltip.queryByText('(reported)')).toBeNull();
  });

  it('shows only the token segment when cost and timing are missing', () => {
    const { container } = renderUsage({ totalTokens: 1540 });

    expect(container).toHaveTextContent('1.5k tok');
    expect(container.textContent).not.toContain('tok/s');
    expect(container.textContent).not.toContain('$');
    expect(container.textContent).not.toContain('·');
  });

  it('renders nothing when the usage carries no displayable data', () => {
    const { container } = renderUsage({});
    expect(container).toBeEmptyDOMElement();

    const { container: nullContainer } = renderUsage({
      inputTokens: null,
      outputTokens: null,
      totalTokens: null,
      cost: null,
      elapsedMs: null,
    });
    expect(nullContainer).toBeEmptyDOMElement();
  });

  it('breaks down tokens and cost in the tooltip on hover', async () => {
    const user = userEvent.setup();
    renderUsage(FULL_USAGE);

    await user.hover(screen.getByText('1.5k tok'));

    // Radix mirrors the tooltip children into the role="tooltip" node; scoping
    // there keeps queries unique (the visible popper duplicates the text).
    const tooltip = within(await screen.findByRole('tooltip'));

    expect(tooltip.getByText('Input')).toBeInTheDocument();
    expect(tooltip.getByText('1.2k')).toBeInTheDocument();
    expect(tooltip.getByText('uncached input')).toBeInTheDocument();
    expect(tooltip.getByText('400')).toBeInTheDocument();
    expect(tooltip.getByText('Output')).toBeInTheDocument();
    expect(tooltip.getByText('340')).toBeInTheDocument();
    expect(tooltip.getByText('$0.012')).toBeInTheDocument();
    expect(tooltip.queryByText('(estimated)')).toBeNull();
  });

  it('shows request time and streaming duration separately', async () => {
    const user = userEvent.setup();
    renderUsage(FULL_USAGE);
    await user.hover(screen.getByText('1.5k tok'));
    const tooltip = within(await screen.findByRole('tooltip'));
    expect(tooltip.getByText('Request time')).toBeInTheDocument();
    expect(tooltip.getByText('Streaming')).toBeInTheDocument();
    expect(tooltip.getByText('3.4s')).toBeInTheDocument();
    expect(tooltip.queryByText(/not pure compute times/)).toBeNull();
  });

  it('shows unknown timing when only tokens are reported', async () => {
    const user = userEvent.setup();
    renderUsage({ totalTokens: 5 });
    await user.hover(screen.getByText('5 tok'));
    const tooltip = within(await screen.findByRole('tooltip'));
    expect(tooltip.getAllByText('Unknown')).toHaveLength(3);
  });

  it('shows timing-only usage and never displays a negative remainder', async () => {
    const user = userEvent.setup();
    renderUsage({ elapsedMs: 1000, timeToFirstTokenMs: 2000 });
    await user.hover(screen.getByText('1s'));
    const tooltip = within(await screen.findByRole('tooltip'));
    expect(tooltip.getByText('Unknown')).toBeInTheDocument();
    expect(tooltip.queryByText('-1.0s')).not.toBeInTheDocument();
  });

  it('keeps partial streaming usage accessible without presenting TTFT as request time', async () => {
    const user = userEvent.setup();
    const { rerender } = renderUsage({ inputTokens: 10, timeToFirstTokenMs: 200 });
    const trigger = screen.getByRole('button', { name: 'Message usage and timing' });
    expect(trigger).toHaveTextContent('');
    await user.tab();
    const tooltip = within(await screen.findByRole('tooltip'));
    expect(tooltip.getByText('200ms')).toBeInTheDocument();
    expect(tooltip.getAllByText('Unknown')).toHaveLength(2);
    rerender(<MessageUsageStats usage={{ totalTokens: 30, elapsedMs: 1000 }} />);
    expect(trigger).toHaveTextContent('1s·30 tok');
  });
});
