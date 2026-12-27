import { act, render, screen, waitFor } from '@testing-library/react';
import { describe, expect, it, vi } from 'vitest';
import { IntlTestWrapper } from '../i18n/test-utils';
import type { DirectoryEntry } from '../preload';
import MentionPopover from './MentionPopover';

vi.mock('../acp/autocomplete', () => ({
  listAgentMentionItems: vi.fn().mockResolvedValue([]),
  listSlashCommandItems: vi.fn().mockResolvedValue([]),
}));

const props = {
  onClose: vi.fn(),
  onSelect: vi.fn(),
  position: { x: 0, y: 0 },
  query: '',
  isSlashCommand: false,
  selectedIndex: -1,
  onSelectedIndexChange: vi.fn(),
  workingDir: '/workspace',
};

describe('MentionPopover scan resource limits', () => {
  it('caps filesystem operations across a high-fanout tree', async () => {
    const listDirectoryEntries = vi.fn(async (directory: string) => {
      const depth = directory.slice(props.workingDir.length).split('/').filter(Boolean).length;
      return depth < 4
        ? ['dir-a', 'dir-b', 'dir-c', 'dir-d'].map((name) => ({ name, isDirectory: true }))
        : [];
    });
    window.electron.listDirectoryEntries = listDirectoryEntries;

    render(<MentionPopover {...props} isOpen />, { wrapper: IntlTestWrapper });

    await waitFor(() => expect(screen.queryByText('Scanning files...')).not.toBeInTheDocument());
    expect(listDirectoryEntries.mock.calls.length).toBeLessThanOrEqual(100);
  });

  it('stops scheduling filesystem operations after the popover closes', async () => {
    let resolveRoot!: (entries: DirectoryEntry[]) => void;
    const rootEntries = new Promise<DirectoryEntry[]>((resolve) => {
      resolveRoot = resolve;
    });
    const listDirectoryEntries = vi.fn((directory: string) =>
      directory === props.workingDir ? rootEntries : Promise.resolve([])
    );
    window.electron.listDirectoryEntries = listDirectoryEntries;

    const { rerender } = render(<MentionPopover {...props} isOpen />, {
      wrapper: IntlTestWrapper,
    });
    await waitFor(() => expect(listDirectoryEntries).toHaveBeenCalledTimes(1));

    rerender(<MentionPopover {...props} isOpen={false} />);
    await act(async () => {
      resolveRoot([{ name: 'child', isDirectory: true }]);
      await rootEntries;
    });

    expect(listDirectoryEntries).toHaveBeenCalledTimes(1);
  });

  it('uses filesystem types for engineering files and dotted directories', async () => {
    const listDirectoryEntries = vi.fn(async (directory: string) => {
      if (directory === props.workingDir) {
        return [
          { name: 'results.vtu', isDirectory: true },
          { name: 'README', isDirectory: false },
          { name: 'dam_wall.step', isDirectory: false },
        ];
      }
      if (directory === `${props.workingDir}/results.vtu`) {
        return [{ name: 'dam_break_mesh.vtu', isDirectory: false }];
      }
      return [];
    });
    window.electron.listDirectoryEntries = listDirectoryEntries;

    render(<MentionPopover {...props} isOpen />, { wrapper: IntlTestWrapper });

    expect(await screen.findByText('README')).toBeInTheDocument();
    expect(screen.getByText('results.vtu').closest('[data-selected]')).toHaveTextContent('DIR');
    expect(screen.getByText('dam_wall.step').closest('[data-selected]')).toHaveTextContent('step');
    expect(screen.getByText('dam_break_mesh.vtu').closest('[data-selected]')).toHaveTextContent('vtu');
    expect(listDirectoryEntries.mock.calls).toEqual([
      [props.workingDir],
      [`${props.workingDir}/results.vtu`],
    ]);
  });
});
