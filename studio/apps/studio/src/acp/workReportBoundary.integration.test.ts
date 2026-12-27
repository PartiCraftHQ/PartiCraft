import type { SessionNotification } from '@agentclientprotocol/sdk';
import { afterEach, describe, expect, it } from 'vitest';
import { deriveMessageRowContexts } from '../components/messageRowContext';
import { ChatState } from '../types/chatState';
import {
  getAnyToolConfirmationData,
  getTextAndImageContent,
  getToolRequests,
  type Message,
} from '../types/message';
import { assistantDisplayText } from '../utils/assistantPresentation';
import {
  acpChatSessionActions as actions,
  acpChatSessionStore as store,
  acpPermissionUserInputRequestId,
} from './chatSessionStore';
import { createAcpSessionNotificationAdapter } from './sessionNotificationAdapter';

const SESSION = 'public-work-report-integration';
const PRIVATE = 'PRIVATE_REASONING_SENTINEL_DO_NOT_PUBLISH';

function text(id: string, value: string, channel?: 'commentary' | 'final'): SessionNotification {
  return {
    sessionId: SESSION,
    update: {
      sessionUpdate: 'agent_message_chunk',
      messageId: id,
      content: { type: 'text', text: value },
      _meta: { particraft: { messageId: id, ...(channel ? { messageChannel: channel } : {}) } },
    },
  };
}

function thought(id: string): SessionNotification {
  return {
    sessionId: SESSION,
    update: {
      sessionUpdate: 'agent_thought_chunk',
      messageId: id,
      content: { type: 'text', text: PRIVATE },
    },
  };
}

function tool(id: string, messageId: string): SessionNotification {
  return {
    sessionId: SESSION,
    update: {
      sessionUpdate: 'tool_call',
      toolCallId: id,
      title: 'Inspect geometry',
      status: 'in_progress',
      rawInput: { path: 'actual-model.step' },
      _meta: { particraft: { messageId } },
    },
  };
}

function toolResult(id: string, messageId: string, failed = false): SessionNotification {
  return {
    sessionId: SESSION,
    update: {
      sessionUpdate: 'tool_call_update',
      toolCallId: id,
      status: failed ? 'failed' : 'completed',
      content: [
        {
          type: 'content',
          content: { type: 'text', text: failed ? '实际失败，未保存修改。' : '实际检查完成。' },
        },
      ],
      _meta: { particraft: { messageId } },
    },
  };
}

function publicText(message: Message): string {
  return getTextAndImageContent(message).textContent;
}

afterEach(() => actions.deleteSnapshot(SESSION));

describe('public work-report boundaries through ACP adaptation and chat state', () => {
  it('never stores private thought deltas or creates phantom bubbles from channel updates', () => {
    const adapter = createAcpSessionNotificationAdapter();
    adapter.apply(thought('private-only'));
    adapter.apply(text('not-streamed', '', 'final'));
    expect(adapter.getMessages()).toEqual([]);
    adapter.apply(text('public-1', '先核对模型尺寸，再检查网格。'));
    adapter.apply(thought('public-1'));
    adapter.apply(text('public-1', '', 'commentary'));
    const messages = adapter.getMessages();
    expect(messages).toHaveLength(1);
    expect(messages[0]).toMatchObject({
      id: 'public-1',
      metadata: { messageChannel: 'commentary' },
    });
    expect(publicText(messages[0])).toBe('先核对模型尺寸，再检查网格。');
    expect(JSON.stringify(messages)).not.toContain(PRIVATE);
  });

  it('preserves public mixed text/tool content and correlates out-of-order tool results by ID', () => {
    const adapter = createAcpSessionNotificationAdapter();
    const report = 'I will inspect both parts.\n```python\nprint("inspection")\n```';
    adapter.apply(text('report-1', report));
    adapter.apply(tool('inspect-left', 'report-1'));
    adapter.apply(tool('inspect-right', 'report-1'));
    adapter.apply(text('report-1', '', 'commentary'));
    adapter.apply(toolResult('inspect-right', 'result-right', true));
    adapter.apply(toolResult('inspect-left', 'result-left'));
    const messages = adapter.getMessages();
    const row = messages.findIndex((message) => message.id === 'report-1');
    expect(getToolRequests(messages[row]).map((request) => request.id)).toEqual([
      'inspect-left',
      'inspect-right',
    ]);
    expect(assistantDisplayText(publicText(messages[row]), true, true, 'zh-CN')).toBe(report);
    const states = deriveMessageRowContexts(messages)[row].toolStates;
    expect(states.map((state) => state.response?.id)).toEqual(['inspect-left', 'inspect-right']);
    expect(states[1].response?.toolResult).toMatchObject({
      status: 'success',
      value: { isError: true },
    });
  });

  it('keeps a long complete final answer and stable copy/branch identity after streaming classification', () => {
    const adapter = createAcpSessionNotificationAdapter();
    const complete = `# 结果\n${'尺寸检查通过；这里是详细结果。\n'.repeat(2048)}FINAL-END`;
    const midpoint = Math.floor(complete.length / 2);
    adapter.apply(text('final-1', complete.slice(0, midpoint)));
    adapter.apply(text('final-1', complete.slice(midpoint)));
    adapter.apply(text('final-1', '', 'final'));
    const [message] = adapter.getMessages();
    expect(message.id).toBe('final-1');
    expect(message.metadata.messageChannel).toBe('final');
    expect(assistantDisplayText(publicText(message), false, false, 'zh-CN')).toBe(complete);
    const restored = createAcpSessionNotificationAdapter(JSON.parse(JSON.stringify([message])));
    expect(restored.getMessages()).toEqual([message]);
  });

  it('sanitizes legacy thought blocks on history restore without changing original input or public questions', () => {
    const legacy: Message = {
      id: 'legacy-public',
      role: 'assistant',
      created: 1,
      metadata: { userVisible: true, agentVisible: true },
      content: [
        { type: 'thinking', thinking: PRIVATE, signature: 'provider-signature' },
        { type: 'redactedThinking', data: 'PRIVATE_REDACTED' },
        { type: 'text', text: '这会修改原来的两个面。是否继续？\nQUESTION-END' },
      ],
    };
    const initial = JSON.stringify(legacy);
    const adapter = createAcpSessionNotificationAdapter([legacy]);
    const messages = adapter.getMessages();
    actions.applyHistoryPage(SESSION, {
      messages: [legacy],
      bytes: initial.length,
      nextCursor: null,
      oversized: false,
    });
    expect(JSON.stringify(messages)).not.toContain(PRIVATE);
    expect(JSON.stringify(store.getSnapshot(SESSION)?.messages)).not.toContain(PRIVATE);
    expect(publicText(messages[0])).toBe('这会修改原来的两个面。是否继续？\nQUESTION-END');
    expect(messages[0].metadata.messageChannel).toBeUndefined();
    expect(JSON.stringify(legacy)).toBe(initial);
  });

  it('restores persisted public channels through the local-history path and keeps branch identity', () => {
    const raw = {
      id: 'persisted-final',
      role: 'assistant' as const,
      created: 2,
      metadata: {
        userVisible: true,
        agentVisible: true,
        operations: { 'particraft.publicMessage': { channel: 'final' } },
      },
      content: [{ type: 'text' as const, text: '重新打开对话后仍保留完整结果。\nRESTORED-END' }],
    };
    actions.applyHistoryPage(SESSION, {
      messages: [raw],
      bytes: 100,
      nextCursor: null,
      oversized: false,
    });
    const [restored] = store.getSnapshot(SESSION)!.messages;
    expect(restored.metadata.messageChannel).toBe('final');
    expect(restored.id).toBe('persisted-final');
    expect(publicText(restored)).toBe('重新打开对话后仍保留完整结果。\nRESTORED-END');
    expect(
      createAcpSessionNotificationAdapter([raw]).getMessages()[0].metadata.messageChannel
    ).toBe('final');
  });

  it('keeps confirmation interactive while channel-only updates arrive and ignores stale prompt completion', () => {
    actions.startPromptAttempt(SESSION, 'attempt-current');
    actions.applyAcpSessionNotification(text('report-confirm', '模型需要改动，请先确认。'));
    actions.applyAcpSessionNotification(tool('needs-approval', 'report-confirm'));
    actions.applyPermissionRequest({
      generation: 'permission-generation',
      request: {
        sessionId: SESSION,
        options: [{ optionId: 'allow', name: 'Allow once', kind: 'allow_once' }],
        toolCall: {
          toolCallId: 'needs-approval',
          title: 'Repair geometry',
          rawInput: { preserve_faces: true },
          content: [
            {
              type: 'content',
              content: { type: 'text', text: '确认保留原文件并修复两条边？\nCONFIRM-END' },
            },
          ],
        },
      },
    });
    actions.applyAcpSessionNotification(text('report-confirm', '', 'commentary'));
    actions.applyAcpSessionNotification(thought('report-confirm'));
    expect(actions.finishPromptAttemptIfCurrent(SESSION, 'attempt-old')).toBe(false);
    let snapshot = store.getSnapshot(SESSION)!;
    expect(snapshot.chatState).toBe(ChatState.WaitingForUserInput);
    expect(snapshot.activePromptAttemptId).toBe('attempt-current');
    const confirmation = snapshot.messages.map(getAnyToolConfirmationData).find(Boolean);
    expect(confirmation?.prompt).toBe('确认保留原文件并修复两条边？\nCONFIRM-END');
    const context = deriveMessageRowContexts(snapshot.messages).find(
      (row) => row.toolStates.length > 0
    )!;
    expect(context.toolStates[0].isPending).toBe(true);
    actions.resolveUserInputRequest(SESSION, acpPermissionUserInputRequestId('needs-approval'));
    snapshot = store.getSnapshot(SESSION)!;
    expect(snapshot.chatState).toBe(ChatState.Streaming);
    expect(snapshot.activePromptAttemptId).toBe('attempt-current');
  });

  it('preserves cancelled partial output and real errors without converting them into final answers', () => {
    actions.startPromptAttempt(SESSION, 'attempt-cancel');
    actions.applyAcpSessionNotification(text('partial-1', '已检查第一部分，第二部分尚未完成。'));
    actions.applyAcpSessionNotification(text('partial-1', '', 'commentary'));
    actions.startPromptCancellation(SESSION, 'attempt-cancel');
    actions.clearPromptCancellation(SESSION, 'attempt-cancel');
    expect(actions.finishPromptAttemptIfCurrent(SESSION, 'attempt-cancel')).toBe(false);
    const snapshot = store.getSnapshot(SESSION)!;
    expect(snapshot.chatState).toBe(ChatState.Idle);
    expect(snapshot.messages[0].metadata.messageChannel).toBe('commentary');
    expect(publicText(snapshot.messages[0])).toBe('已检查第一部分，第二部分尚未完成。');
    const adapter = createAcpSessionNotificationAdapter(snapshot.messages);
    adapter.apply(text('error-1', '执行失败，结果没有保存。\nERROR-END', 'commentary'));
    expect(adapter.getMessages().at(-1)?.metadata.messageChannel).not.toBe('final');
    expect(publicText(adapter.getMessages().at(-1)!)).toContain('ERROR-END');
  });
});
