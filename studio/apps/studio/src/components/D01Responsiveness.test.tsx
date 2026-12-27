import { act, cleanup, fireEvent, render, screen } from '@testing-library/react';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { ToolActivityGroup } from './ToolActivityGroup';
import { toolActivityDescription } from './ToolCallWithResponse';
import { useNativeGeometryState } from './Geometry/NativeGeometryPanel';
import { IntlTestWrapper } from '../i18n/test-utils';
import { createIntl, createIntlCache } from 'react-intl';

const intl = createIntl({ locale: 'en', messages: {} }, createIntlCache());
const originalElectron = window.electron;
afterEach(() => {
  cleanup();
  vi.useRealTimers();
  window.electron = originalElectron;
});
describe('D01 responsiveness regressions', () => {
  it('keeps historical errors in process detail while showing current work', () => {
    render(
      <ToolActivityGroup
        count={5}
        running
        errorCount={1}
        status="Import robot assembly"
        attachments={null}
      >
        <div>Original failure diagnostic</div>
      </ToolActivityGroup>,
      { wrapper: IntlTestWrapper }
    );
    expect(screen.getByText('Import robot assembly')).toBeVisible();
    const currentWork = screen.getByRole('button', { name: 'Import robot assembly' });
    expect(screen.queryByRole('button', { name: /failed actions/ })).not.toBeInTheDocument();
    expect(currentWork).toHaveAttribute('aria-expanded', 'true');
    fireEvent.click(currentWork);
    expect(currentWork).toHaveAttribute('aria-expanded', 'false');
    expect(screen.queryByText('Original failure diagnostic')).not.toBeInTheDocument();
    fireEvent.click(currentWork);
    expect(currentWork).toHaveAttribute('aria-expanded', 'true');
    expect(screen.getByText('Original failure diagnostic')).toBeVisible();
    expect(screen.getByText('Import robot assembly')).toBeVisible();
    fireEvent.click(currentWork);
    expect(currentWork).toHaveAttribute('aria-expanded', 'false');
    expect(screen.queryByText('Original failure diagnostic')).not.toBeInTheDocument();
    expect(screen.queryByRole('button', { name: /failed actions/ })).not.toBeInTheDocument();
  });
  it('keeps the localized action with a public stage title and omits serialized arguments', () => {
    expect(
      toolActivityDescription(
        {
          name: 'mpm-solver-api__run_native_geometry',
          arguments: { title: 'Import robot assembly' },
        },
        intl
      )
    ).toBe('Run native modeling script · Import robot assembly');
    expect(
      toolActivityDescription(
        { name: 'run_native_geometry', arguments: { title: '{"internal":"data"}' } },
        intl
      )
    ).toBe('Run native modeling script');
  });
  it('does not serialize the full document while polling for revisions', async () => {
    vi.useFakeTimers();
    const state = {
      ok: true,
      summary: 'real snapshot',
      engine: null,
      task: null,
      document: {
        provider: 'native',
        label: 'Robot',
        revision: 1,
        documents: [],
        toJSON: () => {
          throw new Error('Full geometry serialization is forbidden in renderer polling');
        },
      },
      references: [],
    };
    window.electron = {
      geometry: { state: vi.fn(async () => state) },
    } as unknown as typeof window.electron;
    function Publication() {
      const value = useNativeGeometryState('/owned/project');
      return <output>{value?.document?.label ?? 'empty'}</output>;
    }
    render(<Publication />);
    await act(async () => {
      await Promise.resolve();
    });
    expect(screen.getByText('Robot')).toBeInTheDocument();
  });
});
