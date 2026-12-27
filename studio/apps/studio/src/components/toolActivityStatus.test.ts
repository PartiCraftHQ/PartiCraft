import { expect, it } from 'vitest';
import type { ToolResponseMessageContent } from '../types/message';
import {
  combinedToolActivityStatus,
  isInterruptedToolResult,
  toolActivityStatus,
  workToolOutcomes,
} from './toolActivityStatus';

function response(structuredContent: unknown, isError = false): ToolResponseMessageContent {
  return {
    type: 'toolResponse',
    id: 'r',
    toolResult: { status: 'success', value: { content: [], isError, structuredContent } },
  };
}
it('requires an actual complete successful result for a green marker, without treating arbitrary false/zero data as failure', () => {
  expect(toolActivityStatus(response({ valid: false, particle_count: 0 }))).toBe('success');
  expect(toolActivityStatus(response({ ok: false }))).toBe('error');
  expect(toolActivityStatus(response({ task: { status: 'failed' } }))).toBe('error');
  expect(toolActivityStatus(response({}, true))).toBe('error');
  expect(toolActivityStatus(undefined, true)).toBe('loading');
  expect(toolActivityStatus(undefined, false)).toBe('pending');
  expect(toolActivityStatus(undefined, true, true)).toBe('pending');
  expect(toolActivityStatus(undefined, true, false, true)).toBe('pending');
});
it('keeps a merged run active until all calls settle and preserves any failed outcome', () => {
  expect(combinedToolActivityStatus(['success', 'loading'])).toBe('loading');
  expect(combinedToolActivityStatus(['success', 'error'])).toBe('error');
  expect(combinedToolActivityStatus(['success', 'pending'])).toBe('pending');
  expect(combinedToolActivityStatus(['success', 'success'])).toBe('success');
});

it('clears the error marker only for an actual successful retry of the same native operation', () => {
  const attempt = (title: string, source: string, toolResponse: ToolResponseMessageContent) => ({
    toolRequest: {
      type: 'toolRequest' as const,
      id: source,
      toolCall: {
        status: 'success' as const,
        value: { name: 'mpm-solver-api__run_native_geometry', arguments: { title, source } },
      },
    },
    toolResponse,
    isCancelledMessage: false,
    isPendingApproval: false,
  });
  const failed = attempt('小船模型', 'bad script', response({ ok: false }));
  const queued = attempt('小船模型', 'revised', response({ task: { status: 'queued' } }));
  const success = attempt('小船模型', 'complete script', response({ task: { status: 'completed' } }));
  const unrelated = attempt('另一模型', 'a different script', response({ ok: true }));
  expect(workToolOutcomes([failed, unrelated, queued])[0]).toEqual({ status: 'error', recovered: false });
  expect(workToolOutcomes([failed, success, unrelated])[0]).toEqual({ status: 'success', recovered: true });
  expect(workToolOutcomes([success, failed])[1]).toEqual({ status: 'error', recovered: false });
});

it.each(['queued', 'running', 'pending', 'starting', 'cancelled'])(
  'does not mark a %s background task as completed',
  (status) => {
    expect(toolActivityStatus(response({ task: { status } }))).toBe('pending');
  }
);

it.each(['awaiting_confirmation', 'monitoring', 'checking', 'resume_requested'])(
  'keeps resource state %s pending',
  (state) => {
    expect(toolActivityStatus(response({ resource_wait: { state } }))).toBe('pending');
  }
);

it('keeps interrupted waiting unconfirmed without turning real failures into pending results', () => {
  const interrupted = response(
    { status: 'interrupted', execution_status: 'unconfirmed', reason: 'prompt_cancelled' },
    true
  );
  expect(isInterruptedToolResult(interrupted.toolResult)).toBe(true);
  expect(toolActivityStatus(interrupted)).toBe('pending');
  expect(
    toolActivityStatus(response({ status: 'interrupted', reason: 'prompt_cancelled' }, true))
  ).toBe('error');
  expect(toolActivityStatus(response({ task: { status: 'failed' } }, true))).toBe('error');
  const legacy: ToolResponseMessageContent = {
    type: 'toolResponse',
    id: 'legacy',
    toolResult: {
      status: 'success',
      value: {
        content: [{ type: 'text', text: 'Tool call was interrupted before completing' }],
        isError: true,
      },
    },
  };
  expect(isInterruptedToolResult(legacy.toolResult)).toBe(true);
  expect(toolActivityStatus(legacy)).toBe('pending');
  legacy.toolResult = {
    status: 'success',
    value: { content: [{ type: 'text', text: 'A real script failure' }], isError: true },
  };
  expect(toolActivityStatus(legacy)).toBe('error');
});
