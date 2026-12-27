import { expect, it } from 'vitest';
import type { Message } from '../types/message';
import { buildWorkTimeline } from './workTimeline';

function call(id: string, name: string, command?: string): Message {
  return {
    id,
    role: 'assistant',
    created: 1,
    metadata: { userVisible: true, agentVisible: true },
    content: [
      {
        type: 'toolRequest',
        id,
        toolCall: { status: 'success', value: { name, arguments: { command } } },
      },
    ],
  };
}

it('does not merge different operations behind the same editor name or the same generic public label', () => {
  const messages = [
    call('read', 'developer__text_editor', 'view'),
    call('write', 'developer__text_editor', 'write'),
    call('a', 'extension__unknown_a'),
    call('b', 'extension__unknown_b'),
  ];
  expect(
    buildWorkTimeline(messages, [0, 1, 2, 3], [], []).map(
      (entry) => entry.kind === 'tools' && entry.calls.length
    )
  ).toEqual([1, 1, 1, 1]);
});

it('keeps a decision as a boundary even when its interactive row is outside the work record', () => {
  const decision: Message = {
    id: 'decision',
    role: 'assistant',
    created: 1,
    metadata: { userVisible: true, agentVisible: true },
    content: [
      {
        type: 'actionRequired',
        data: {
          actionType: 'toolConfirmation',
          id: 'confirm',
          toolName: 'load_skill',
          arguments: {},
          prompt: 'Confirm',
        },
      },
    ],
  };
  expect(
    buildWorkTimeline(
      [call('a', 'load_skill'), decision, call('b', 'load_skill')],
      [0, 2],
      [],
      []
    ).map((entry) => entry.kind === 'tools' && entry.calls.length)
  ).toEqual([1, 1]);
});

it('groups consecutive calls sharing the same semantic action or exact unknown name with counts', () => {
  const messages = [
    call('w1', 'get_workflow'),
    call('w2', 'mpm-solver-api__get_workflow'),
    call('c1', 'create_precision_cad_model'),
    call('c2', 'create_precision_cad_model'),
    call('c3', 'create_precision_cad_model'),
    call('c4', 'create_precision_cad_model'),
    call('u1', 'extension__unknown_a'),
    call('u2', 'extension__unknown_a'),
  ];
  expect(
    buildWorkTimeline(messages, [0, 1, 2, 3, 4, 5, 6, 7], [], []).map(
      (entry) => entry.kind === 'tools' && entry.calls.length
    )
  ).toEqual([2, 4, 2]);
});

