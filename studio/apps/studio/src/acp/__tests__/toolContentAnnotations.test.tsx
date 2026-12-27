import type { ContentBlock as AcpContentBlock } from '@agentclientprotocol/sdk';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { fireEvent, render, screen } from '@testing-library/react';
import { acpChatSessionActions } from '../chatSessionStore';
import { IntlTestWrapper } from '../../i18n/test-utils';
import ToolCallWithResponse from '../../components/ToolCallWithResponse';

const sessions = new Set<string>();
let sequence = 0;

function throughProtocolStore(content: AcpContentBlock[]) {
  const sessionId = `standard-content-${++sequence}`;
  const toolCallId = `standard-tool-${sequence}`;
  sessions.add(sessionId);
  acpChatSessionActions.applyAcpSessionNotification({
    sessionId,
    update: {
      sessionUpdate: 'tool_call',
      toolCallId,
      title: 'Generic public tool',
      status: 'in_progress',
      rawInput: {},
    },
  });
  const notification = {
    sessionId,
    update: {
      sessionUpdate: 'tool_call_update' as const,
      toolCallId,
      status: 'completed' as const,
      content: content.map((item) => ({ type: 'content' as const, content: item })),
    },
  };
  const original = JSON.stringify(notification);
  const snapshot = acpChatSessionActions.applyAcpSessionNotification(notification);
  const blocks = snapshot.messages.flatMap((message) => message.content);
  const request = blocks.find((item) => item.type === 'toolRequest');
  const response = blocks.find((item) => item.type === 'toolResponse');
  if (!request || !response || response.toolResult.status !== 'success')
    throw new Error('Formal protocol notification did not produce its actual request/result');
  const value = response.toolResult.value;
  if (!value || typeof value !== 'object' || !('content' in value) || !Array.isArray(value.content))
    throw new Error('Formal protocol result has no content array');
  const outputContent: unknown[] = value.content;
  expect(JSON.stringify(notification)).toBe(original);
  return { request, response, content: outputContent };
}

afterEach(() => {
  for (const sessionId of sessions) acpChatSessionActions.deleteSnapshot(sessionId);
  sessions.clear();
});

beforeEach(() => {
  vi.mocked(window.electron.getSetting).mockResolvedValue('detailed');
});

const nativeBlocks: Array<[string, AcpContentBlock]> = [
  ['text', { type: 'text', text: 'actual text', _meta: { trace: 'text-origin' } }],
  [
    'image',
    { type: 'image', data: 'aW1hZ2U=', mimeType: 'image/png', _meta: { trace: 'image-origin' } },
  ],
  [
    'audio',
    { type: 'audio', data: 'YXVkaW8=', mimeType: 'audio/wav', _meta: { trace: 'audio-origin' } },
  ],
  [
    'resource_link',
    {
      type: 'resource_link',
      uri: 'https://example.test/result.pdf',
      name: 'result.pdf',
      title: 'Actual report',
      mimeType: 'application/pdf',
      size: 1200,
      _meta: { trace: 'link-origin' },
    },
  ],
  [
    'embedded text',
    {
      type: 'resource',
      resource: {
        uri: 'mcp://example/text',
        text: 'resource body',
        mimeType: 'text/plain',
        _meta: { trace: 'inner-text' },
      },
      _meta: { trace: 'resource-origin' },
    },
  ],
  [
    'embedded blob',
    {
      type: 'resource',
      resource: {
        uri: 'mcp://example/binary',
        blob: 'YmluYXJ5',
        mimeType: 'application/octet-stream',
        _meta: { trace: 'inner-blob' },
      },
      _meta: { trace: 'resource-origin' },
    },
  ],
];

describe('standard ACP content annotations through the formal session store', () => {
  it.each(nativeBlocks)(
    'preserves %s payload, metadata and all standard annotations',
    (_name, base) => {
      const block: AcpContentBlock = {
        ...base,
        annotations: {
          audience: ['assistant'],
          priority: 0.6,
          lastModified: '2026-10-19T00:00:00Z',
          _meta: { provenance: 'annotation-origin' },
        },
      };
      const { content } = throughProtocolStore([block]);
      expect(content).toEqual([block]);
    }
  );

  it.each(nativeBlocks)('retains an explicitly null annotations value for %s', (_name, base) => {
    const block: AcpContentBlock = { ...base, annotations: null };
    expect(throughProtocolStore([block]).content).toEqual([block]);
  });

  it.each(nativeBlocks)(
    'does not invent annotations or lose original metadata for %s when absent',
    (_name, block) => {
      const { content } = throughProtocolStore([block]);
      expect(content).toEqual([block]);
      expect(content[0]).not.toHaveProperty('annotations');
    }
  );

  it('keeps assistant-only text and resource links out of user output after real ACP conversion', async () => {
    const { request, response } = throughProtocolStore([
      { type: 'text', text: 'public diagnostic', annotations: { audience: ['user'] } },
      { type: 'text', text: 'assistant-only diagnostic', annotations: { audience: ['assistant'] } },
      { type: 'text', text: 'no-audience diagnostic', annotations: { audience: [] } },
      {
        type: 'resource_link',
        uri: 'https://example.test/public',
        name: 'Public report',
        annotations: { audience: ['user'] },
      },
      {
        type: 'resource_link',
        uri: 'https://example.test/internal',
        name: 'Assistant-only report',
        annotations: { audience: ['assistant'] },
      },
    ]);
    render(
      <ToolCallWithResponse
        toolRequest={request}
        toolResponse={response}
        isCancelledMessage={false}
        isPendingApproval={false}
      />,
      { wrapper: IntlTestWrapper }
    );
    fireEvent.click(screen.getByRole('button', { name: /Run tool/i }));
    expect(screen.getByRole('link', { name: 'Public report' })).toBeVisible();
    fireEvent.click(screen.getByRole('button', { name: 'Technical details' }));
    expect(await screen.findByText('public diagnostic')).toBeVisible();
    expect(screen.queryByText('assistant-only diagnostic')).not.toBeInTheDocument();
    expect(screen.queryByText('no-audience diagnostic')).not.toBeInTheDocument();
    expect(screen.queryByText('Assistant-only report')).not.toBeInTheDocument();
  });

  it('preserves existing user/assistant image routing and deliverable metadata across ACP conversion', () => {
    const image = {
      type: 'image' as const,
      data: 'aW1hZ2U=',
      mimeType: 'image/png',
      _meta: { 'particraft/presentation': 'deliverable' },
    };
    const { request, response } = throughProtocolStore([
      { ...image, annotations: { audience: ['assistant'] } },
      { ...image, annotations: { audience: ['user'] } },
    ]);
    render(
      <ToolCallWithResponse
        toolRequest={request}
        toolResponse={response}
        isCancelledMessage={false}
        isPendingApproval={false}
      />,
      { wrapper: IntlTestWrapper }
    );
    expect(screen.getAllByRole('img')).toHaveLength(1);
  });
});
