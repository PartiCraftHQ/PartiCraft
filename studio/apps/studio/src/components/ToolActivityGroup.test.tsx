import { fireEvent, render, screen, within } from '@testing-library/react';
import { describe, expect, it } from 'vitest';
import { useEffect } from 'react';
import { IntlTestWrapper } from '../i18n/test-utils';
import { ToolActivityGroup } from './ToolActivityGroup';

describe('tool process folding', () => {
  it('shows minute and second precision for a one-minute history', () => {
    render(
      <ToolActivityGroup running={false} startedAt={0} completedAt={68000} attachments={null}>
        <div>Step</div>
      </ToolActivityGroup>,
      { wrapper: IntlTestWrapper }
    );
    expect(screen.getByTestId('work-elapsed')).toHaveTextContent('1m 08s');
  });

  it('keeps failures in the record without a second collapsed status', () => {
    render(
      <ToolActivityGroup running={false} errorCount={1} attachments={null}>
        <div>Failed step</div>
      </ToolActivityGroup>,
      { wrapper: IntlTestWrapper }
    );
    expect(screen.queryByRole('status')).toBeNull();
    fireEvent.click(screen.getByRole('button'));
    expect(screen.getByText('Failed step')).toBeVisible();
  });

  it('keeps working images inside disclosure and completed deliverables visible', () => {
    const content = (running: boolean) => (
      <ToolActivityGroup running={running} attachments={<div>Actual image</div>}>
        <div>Tool details</div>
      </ToolActivityGroup>
    );
    const { rerender } = render(content(true), { wrapper: IntlTestWrapper });
    expect(screen.getByText('Tool details')).toBeVisible();
    expect(screen.getByText('Actual image')).toBeVisible();
    expect(screen.getByRole('button')).toHaveAttribute('aria-expanded', 'true');
    fireEvent.click(screen.getByRole('button'));
    expect(screen.getByRole('button')).toHaveAttribute('aria-expanded', 'false');
    expect(screen.queryByText('Tool details')).not.toBeInTheDocument();
    fireEvent.click(screen.getByRole('button'));
    expect(screen.getByText('Tool details')).toBeVisible();
    expect(within(screen.getByTestId('work-record')).getByText('Actual image')).toBeVisible();
    rerender(content(false));
    // An explicit reopen survives completion. Deliverables move outside the record.
    expect(screen.getByRole('button')).toHaveAttribute('aria-expanded', 'true');
    expect(screen.getByText('Tool details')).toBeVisible();
    fireEvent.click(screen.getByRole('button'));
    expect(screen.getByRole('button')).toHaveAttribute('aria-expanded', 'false');
    expect(screen.queryByText('Tool details')).not.toBeInTheDocument();
    expect(screen.queryByTestId('work-record')).not.toBeInTheDocument();
    expect(screen.getAllByText('Actual image')).toHaveLength(1);
    expect(screen.getByText('Actual image')).toBeVisible();
    fireEvent.click(screen.getByRole('button'));
    expect(screen.getByRole('button')).toHaveAttribute('aria-expanded', 'true');
    expect(screen.getByText('Tool details')).toBeVisible();
    expect(
      within(screen.getByTestId('work-record')).queryByText('Actual image')
    ).not.toBeInTheDocument();
    expect(screen.getAllByText('Actual image')).toHaveLength(1);
    rerender(content(false));
    expect(screen.getByRole('button')).toHaveAttribute('aria-expanded', 'true');
    fireEvent.click(screen.getByRole('button'));
    expect(screen.getByRole('button')).toHaveAttribute('aria-expanded', 'false');
    expect(screen.queryByText('Tool details')).not.toBeInTheDocument();
    expect(screen.getByText('Actual image')).toBeVisible();
  });

  it('does not mount historical tool parsers and subscriptions until opened', () => {
    let mounts = 0;
    let active = 0;
    function HistoricalPayload() {
      mounts += 1;
      useEffect(() => {
        active += 1;
        return () => {
          active -= 1;
        };
      }, []);
      return <pre>{'large result '.repeat(1000)}</pre>;
    }
    render(
      <ToolActivityGroup running={false} attachments={<div>Delivered files</div>}>
        <HistoricalPayload />
      </ToolActivityGroup>,
      { wrapper: IntlTestWrapper }
    );
    expect(mounts).toBe(0);
    expect(active).toBe(0);
    fireEvent.click(screen.getByRole('button'));
    expect(active).toBe(1);
    fireEvent.click(screen.getByRole('button'));
    expect(active).toBe(0);
    expect(screen.getByText('Delivered files')).toBeVisible();
  });
});
