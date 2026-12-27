import { beforeEach, expect, it, vi } from 'vitest';
import type { Message } from '../types/message';
import {
  compactWorkDuration,
  createWorkTimingLookup,
  finishWorkTiming,
  readWorkTimings,
} from './workTiming';

it('uses seconds below two minutes and compact minutes after that boundary', () => {
  expect([0, 44_000, 119_000, 120_000, 125_000, 540_000].map(compactWorkDuration)).toEqual([
    '0s',
    '44s',
    '119s',
    '2min',
    '2.1min',
    '9min',
  ]);
});

const metadata = { userVisible: true, agentVisible: true };
const input = (id: string): Message => ({
  id,
  role: 'user',
  created: 1,
  metadata,
  content: [{ type: 'text', text: 'The same request' }],
});
const answer = (id: string): Message => ({
  id,
  role: 'assistant',
  created: 2,
  metadata,
  content: [{ type: 'text', text: 'The same answer' }],
});
function finish(messages: Message[], at: number) {
  const now = vi.spyOn(Date, 'now').mockReturnValue(at);
  try {
    finishWorkTiming('session', messages);
  } finally {
    now.mockRestore();
  }
}
beforeEach(() => localStorage.clear());

it('restores a saved endpoint through the exact assistant ID after SQLite canonicalizes the optimistic user ID', () => {
  const live = [input('optimistic-user'), answer('stable-reply')];
  finish(live, 29_000);
  const saved = readWorkTimings('session');
  const restored = [input('canonical-sqlite-user'), answer('stable-reply')];
  expect(createWorkTimingLookup(saved)(restored)).toEqual({
    startedAt: 1000,
    completedAt: 29_000,
    assistantMessageIds: ['stable-reply'],
  });
  // Paging can expose a reply before its user input without inventing a turn.
  expect(createWorkTimingLookup(saved)([restored[1]])).toBe(saved['optimistic-user']);
  restored[1] = { ...restored[1], metadata: { ...metadata, messageChannel: 'final' } };
  expect(createWorkTimingLookup(saved)(restored)?.completedAt).toBe(29_000);
});

it('isolates identical text in two turns created in the same second and refuses time-based matches', () => {
  const first = [input('temp-first'), answer('reply-first')];
  const second = [input('temp-second'), answer('reply-second')];
  finish(first, 29_000);
  finish([...first, ...second], 54_000);
  const lookup = createWorkTimingLookup(readWorkTimings('session'));
  expect(lookup([input('canonical-first'), answer('reply-first')])?.completedAt).toBe(29_000);
  expect(lookup([input('canonical-second'), answer('reply-second')])?.completedAt).toBe(54_000);
  expect(lookup([input('unknown-user'), answer('unknown-reply')])).toBeUndefined();
});

it('continues the same canonicalized turn with the original start and replaces every old assistant alias endpoint', () => {
  const first = [input('temp'), answer('early-reply')];
  finish(first, 29_000);
  const continued = [input('canonical'), answer('early-reply'), answer('continued-reply')];
  finish(continued, 61_000);
  const saved = readWorkTimings('session');
  expect(Object.keys(saved)).toEqual(['canonical']);
  const lookup = createWorkTimingLookup(saved);
  for (const id of ['early-reply', 'continued-reply'])
    expect(lookup([input('another-restored-id'), answer(id)])).toMatchObject({
      startedAt: 1000,
      completedAt: 61_000,
    });
});

it('updates a continued partial page through its unique stable assistant anchor before the user page is loaded', () => {
  finish([input('original-live-user'), answer('early-anchor')], 29_000);
  finish([answer('early-anchor'), answer('new-anchor')], 61_000);
  const saved = readWorkTimings('session');
  expect(Object.keys(saved)).toEqual(['original-live-user']);
  const lookup = createWorkTimingLookup(saved);
  for (const id of ['early-anchor', 'new-anchor'])
    expect(lookup([answer(id)])).toMatchObject({ startedAt: 1000, completedAt: 61_000 });
  finish([answer('unrelated-unanchored-page')], 90_000);
  expect(readWorkTimings('session')).toEqual(saved);
});

it('keeps legacy exact-user timing compatible without guessing an alias from a timestamp or client-only status/approval rows', () => {
  localStorage.setItem(
    'particraft.work-timing.v1:session',
    JSON.stringify({ old: { startedAt: 1000, completedAt: 29_000 } })
  );
  let lookup = createWorkTimingLookup(readWorkTimings('session'));
  expect(lookup([input('old')])?.completedAt).toBe(29_000);
  expect(lookup([input('canonical'), answer('stable')])).toBeUndefined();
  const status: Message = {
    ...answer('acp_status_client-only'),
    content: [{ type: 'systemNotification', notificationType: 'inlineMessage', msg: 'Notice' }],
  };
  const permission: Message = {
    ...answer('permission-client-only'),
    content: [
      {
        type: 'actionRequired',
        data: { actionType: 'toolConfirmation', id: 'approve', toolName: 'tool', arguments: {} },
      },
    ],
  };
  finish([input('new'), status, permission], 31_000);
  lookup = createWorkTimingLookup(readWorkTimings('session'));
  expect(lookup([input('canonical-new'), status, permission])).toBeUndefined();
  expect(readWorkTimings('session').new.assistantMessageIds).toEqual([]);
});

it('refuses ambiguous imported assistant aliases instead of selecting another turn endpoint', () => {
  const lookup = createWorkTimingLookup({
    one: { startedAt: 1000, completedAt: 2000, assistantMessageIds: ['duplicate'] },
    two: { startedAt: 1000, completedAt: 4000, assistantMessageIds: ['duplicate'] },
  });
  expect(lookup([input('canonical'), answer('duplicate')])).toBeUndefined();
});
