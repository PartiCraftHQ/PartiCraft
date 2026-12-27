import { beforeEach, describe, expect, it, vi } from 'vitest';
import { fireEvent, render, screen, waitFor } from '@testing-library/react';
import { IntlTestWrapper } from '../i18n/test-utils';
import { ProjectFileSessionContext } from '../projects/ProjectFileContext';
import { acpGetSessionListItem } from '../acp/sessions';
import type { ContentBlock } from '../types/message';
import ToolCallWithResponse from './ToolCallWithResponse';

vi.mock('../acp/sessions', () => ({ acpGetSessionListItem: vi.fn() }));

function result(content: ContentBlock[], isError = false) {
  const rendered = render(
    <ProjectFileSessionContext.Provider value="source-conversation">
      <ToolCallWithResponse
        isCancelledMessage={false}
        isPendingApproval={false}
        toolRequest={{
          type: 'toolRequest',
          id: 'resource-test',
          toolCall: {
            status: 'success',
            value: { name: 'ordinary-mcp__report', arguments: {} },
          },
        }}
        toolResponse={{
          type: 'toolResponse',
          id: 'resource-test',
          toolResult: {
            status: 'success',
            value: { content, isError },
          },
        }}
      />
    </ProjectFileSessionContext.Provider>,
    { wrapper: IntlTestWrapper }
  );
  const activity = screen.getByRole('button', { name: /Run tool/ });
  expect(activity).toHaveAttribute('aria-expanded', 'false');
  fireEvent.click(activity);
  expect(activity).toHaveAttribute('aria-expanded', 'true');
  return rendered;
}

describe('standard MCP resource links', () => {
  beforeEach(() => {
    vi.mocked(window.electron.getSetting).mockResolvedValue('detailed');
    window.electron.openExternal = vi.fn().mockResolvedValue(undefined);
    window.electron.showMessageBox = vi
      .fn()
      .mockResolvedValue({ response: 0, checkboxChecked: false });
  });

  it('retains actual external destination, literal title and description without reparsing Markdown', async () => {
    const resource: ContentBlock = {
      type: 'resource_link',
      uri: 'https://example.test/report.pdf',
      name: 'report.pdf',
      title: '[Report](javascript:alert(1))',
      description: '<img src=x onerror=alert(1)>',
      mimeType: 'application/pdf',
      size: 4096,
    };
    const raw = JSON.stringify(resource);
    const { container } = result([resource]);
    const link = await screen.findByRole('link', { name: '[Report](javascript:alert(1))' });
    expect(link).toHaveAttribute('href', 'https://example.test/report.pdf');
    expect(screen.getByText('<img src=x onerror=alert(1)>')).toBeVisible();
    expect(container.querySelector('img, script')).toBeNull();
    fireEvent.click(link);
    await waitFor(() => expect(window.electron.openExternal).toHaveBeenCalledWith(resource.uri));
    expect(JSON.stringify(resource)).toBe(raw);
  });

  it('routes local file links through original-conversation main-process authorization', async () => {
    const revealFile = vi.fn().mockResolvedValue(undefined);
    window.electron.projects = { ...window.electron.projects, revealFile };
    vi.mocked(acpGetSessionListItem).mockResolvedValue({
      workingDir: 'E:/source-project',
    } as never);
    result([
      {
        type: 'resource_link',
        name: 'result.pdf',
        title: 'Saved report',
        uri: 'reports/result.pdf',
      },
    ]);
    fireEvent.click(await screen.findByRole('link', { name: 'Saved report' }));
    await waitFor(() =>
      expect(revealFile).toHaveBeenCalledWith(
        'E:/source-project',
        'source-conversation',
        'reports/result.pdf'
      )
    );
    expect(window.electron.openExternal).not.toHaveBeenCalled();
  });

  it('keeps the title readable while rejecting executable protocols through existing URL handling', async () => {
    result([{ type: 'resource_link', name: 'untrusted report', uri: 'javascript:alert(1)' }]);
    const link = (await screen.findByText('untrusted report')).closest('a')!;
    expect(link.getAttribute('href') ?? '').toBe('');
    fireEvent.click(link);
    expect(window.electron.openExternal).not.toHaveBeenCalled();
  });

  it('respects assistant-only annotations and keeps failed-tool resource evidence visible', async () => {
    const assistantOnly: ContentBlock = {
      type: 'resource_link',
      name: 'assistant-only',
      uri: 'https://example.test/internal',
      annotations: { audience: ['assistant'] },
    };
    const { container } = result(
      [
        assistantOnly,
        { type: 'resource_link', name: 'failure-report.json', uri: 'reports/failure-report.json' },
      ],
      true
    );
    expect(await screen.findByText('failure-report.json')).toBeVisible();
    expect(screen.queryByText('assistant-only')).not.toBeInTheDocument();
    expect(screen.getByRole('button', { name: 'Run tool' })).toHaveAttribute('aria-description', 'Failed');
    expect(container.querySelector('[data-outcome="error"]')).toBeInTheDocument();
  });
});
