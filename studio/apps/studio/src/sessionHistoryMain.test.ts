import { DatabaseSync } from 'node:sqlite';
import fs from 'node:fs';
import os from 'node:os';
import path from 'node:path';
import { afterEach, beforeEach, describe, expect, it } from 'vitest';
import { historyStart } from './sessionHistory';
import { readHistoryPage } from './sessionHistoryMain';
import { deriveMessageRowContexts } from './components/messageRowContext';

let directory: string;
let filename: string;
let db: DatabaseSync;
beforeEach(() => {
  directory = fs.mkdtempSync(path.join(os.tmpdir(), 'particraft-history-'));
  filename = path.join(directory, 'sessions.db');
  db = new DatabaseSync(filename);
  db.exec(`CREATE TABLE sessions (id TEXT PRIMARY KEY, recipe_json TEXT, user_recipe_values_json TEXT);
    INSERT INTO sessions VALUES ('s',NULL,NULL);
    CREATE TABLE messages (id INTEGER PRIMARY KEY, session_id TEXT, message_id TEXT,
      role TEXT, created_timestamp INTEGER, content_json TEXT, metadata_json TEXT);
    CREATE INDEX idx_messages_session_created ON messages(session_id, created_timestamp, id);`);
});
afterEach(() => {
  db.close();
  if (
    !path.resolve(directory).startsWith(path.resolve(os.tmpdir()) + path.sep) ||
    !path.basename(directory).startsWith('particraft-history-')
  )
    throw new Error('Unexpected test directory');
  fs.rmSync(directory, { recursive: true });
});

function insert(
  id: number,
  content: unknown = [{ type: 'text', text: `消息 ${id}` }],
  role = 'assistant',
  visible = true,
  created = 100
) {
  db.prepare('INSERT INTO messages VALUES (?,?,?,?,?,?,?)').run(
    id,
    's',
    `m${id}`,
    role,
    created,
    JSON.stringify(content),
    JSON.stringify({ userVisible: visible, agentVisible: true })
  );
}

describe('read-only display history pages', () => {
  it('keeps a long tool turn intact, counts the pending prompt and pages cached turns', () => {
    for (let i = 1; i <= 5; i++) insert(i, undefined, 'user');
    for (let i = 6; i <= 55; i++) insert(i);
    insert(56, [{ type: 'toolResponse', id: 't', toolResult: { status: 'error' } }], 'user');
    insert(57, [{ type: 'actionRequired' }], 'user');
    insert(58, [{ type: 'text', text: 'prompt' }, { type: 'image', data: 'img' }], 'user');
    insert(59);
    insert(60, undefined, 'user');
    const first = readHistoryPage(filename, 's');
    expect(first.messages).toHaveLength(56);
    const previous = readHistoryPage(filename, 's', first.nextCursor!);
    const oldest = readHistoryPage(filename, 's', previous.nextCursor!);
    const cached = [...oldest.messages, ...previous.messages, ...first.messages];
    const start = historyStart(cached);
    expect(start).toBe(4);
    expect(historyStart(cached, start)).toBe(1);
    expect(historyStart(cached, 1)).toBe(0);
    const short = readHistoryPage(filename, 's', undefined, { turns: 3, bytes: 1000 });
    expect(short.messages.map((m) => m.id)).toEqual(['m58', 'm59', 'm60']);
    const long = readHistoryPage(filename, 's', short.nextCursor!, { turns: 3, bytes: 1000 });
    expect(long.oversized).toBe(true);
    expect(long.messages).toEqual(first.messages.slice(0, -3));
  });

  it('uses both limits, stable equal-timestamp cursors, and a snapshot boundary during live appends', () => {
    for (let i = 1; i <= 9; i++) insert(i, undefined, 'user', i !== 8);
    const first = readHistoryPage(filename, 's', undefined, { turns: 3, bytes: 10000 });
    expect(first.messages.map((m) => m.id)).toEqual(['m6', 'm7', 'm9']);
    insert(10);
    const second = readHistoryPage(filename, 's', first.nextCursor!, { turns: 3, bytes: 10000 });
    const third = readHistoryPage(filename, 's', second.nextCursor!, { turns: 3, bytes: 10000 });
    expect([...third.messages, ...second.messages, ...first.messages].map((m) => m.id)).toEqual([
      'm1',
      'm2',
      'm3',
      'm4',
      'm5',
      'm6',
      'm7',
      'm9',
    ]);
    expect(third.nextCursor).toBeNull();
  });

  it('counts UTF-8 bytes and returns one oversized message intact without looping', () => {
    insert(1, undefined, 'user');
    insert(2, [{ type: 'text', text: '中文'.repeat(500) }], 'user');
    insert(3, undefined, 'user');
    const first = readHistoryPage(filename, 's', undefined, { turns: 3, bytes: 500 });
    expect(first.messages.map((m) => m.id)).toEqual(['m3']);
    const large = readHistoryPage(filename, 's', first.nextCursor!, { turns: 3, bytes: 500 });
    expect(large.oversized).toBe(true);
    expect(large.messages[0].content).toEqual([{ type: 'text', text: '中文'.repeat(500) }]);
    expect(large.bytes).toBe(Buffer.byteLength(JSON.stringify(large.messages[0])));
    expect(readHistoryPage(filename, 's', large.nextCursor!).messages[0].id).toBe('m1');
  });

  it('pairs tool requests and responses within a complete turn after prepend without changing stored bytes', () => {
    insert(1, [
      {
        type: 'toolRequest',
        id: 't',
        toolCall: { status: 'success', value: { name: 'tool', arguments: {} } },
      },
    ]);
    insert(
      2,
      [
        {
          type: 'toolResponse',
          id: 't',
          toolResult: {
            status: 'success',
            value: { content: [{ type: 'image', data: 'real-image', mimeType: 'image/png' }] },
          },
        },
      ],
      'user'
    );
    insert(3, undefined, 'user');
    insert(4, undefined, 'user');
    const before = fs.readFileSync(filename);
    const recent = readHistoryPage(filename, 's', undefined, { turns: 1, bytes: 10000 });
    const older = readHistoryPage(filename, 's', recent.nextCursor!);
    const context = deriveMessageRowContexts([...older.messages, ...recent.messages]);
    expect(context[0].toolStates[0].response).toEqual(older.messages[1].content[0]);
    expect(fs.readFileSync(filename)).toEqual(before);
  });

  it('handles empty histories and exact boundaries, rejects malformed cursors, preserves audience filtering', () => {
    expect(readHistoryPage(filename, 's').nextCursor).toBeNull();
    insert(1, [
      { type: 'text', text: 'private', annotations: { audience: ['assistant'] } },
      { type: 'text', text: 'public' },
    ]);
    const page = readHistoryPage(filename, 's', undefined, { turns: 1, bytes: 10000 });
    expect(page.nextCursor).toBeNull();
    expect(page.messages[0].content).toEqual([{ type: 'text', text: 'public' }]);
    expect(() =>
      readHistoryPage(filename, 's', { rowId: NaN, created: 1, snapshotMaxId: 1 })
    ).toThrow('cursor');
  });

  it('keeps display errors, filters assistant-only tool output, and detects hidden saved confirmations', () => {
    insert(1, [{ type: 'text', text: 'a user turn' }], 'user');
    insert(
      2,
      [
        {
          type: 'actionRequired',
          data: { actionType: 'toolConfirmationResponse', id: 'confirmation' },
        },
      ],
      'user',
      false
    );
    insert(
      3,
      [
        {
          type: 'toolResponse',
          id: 'tool',
          toolResult: {
            status: 'success',
            value: {
              content: [
                { type: 'text', text: 'hidden', annotations: { audience: ['assistant'] } },
                { type: 'text', text: 'visible' },
              ],
            },
          },
        },
      ],
      'user'
    );
    insert(4, [{ type: 'error', message: 'original provider error' }]);
    const page = readHistoryPage(filename, 's');
    expect(page.requiresActivation).toBe(true);
    expect(page.messages.map((m) => m.id)).toEqual(['m1', 'm3', 'm4']);
    expect(page.messages[2].content).toEqual([{ type: 'text', text: 'original provider error' }]);
    expect(page.messages[2].metadata.messageError).toBe(true);
    expect(page.messages[1].content[0]).toMatchObject({
      toolResult: { value: { content: [{ type: 'text', text: 'visible' }] } },
    });
  });

  it('projects private reasoning out before IPC without truncating public text or altering provider history', () => {
    const privateThought = 'PRIVATE_REASONING_SENTINEL'.repeat(3000);
    const publicText = '公开进展、问题和最终答复均完整保留。'.repeat(100);
    insert(1, [
      { type: 'thinking', thinking: privateThought, signature: 'provider-signature' },
      { type: 'redactedThinking', data: 'PRIVATE_REASONING_SENTINEL' },
      { type: 'text', text: publicText },
      {
        type: 'toolRequest',
        id: 't',
        toolCall: {
          status: 'success',
          value: { name: 'read_file', arguments: { path: 'model.step' } },
        },
      },
    ]);
    insert(2, [{ type: 'thinking', thinking: privateThought, signature: '' }]);
    insert(3, [{ type: 'error', message: 'original error remains visible' }]);
    db.prepare('UPDATE messages SET metadata_json = ? WHERE id = 1').run(
      JSON.stringify({
        userVisible: true,
        agentVisible: true,
        operations: { 'particraft.publicMessage': { channel: 'commentary' } },
      })
    );
    db.prepare('UPDATE messages SET metadata_json = ? WHERE id = 3').run(
      JSON.stringify({
        userVisible: true,
        agentVisible: true,
        operations: { 'particraft.publicMessage': { channel: 'final' } },
      })
    );
    const original = fs.readFileSync(filename);
    const { messages: combined, nextCursor } = readHistoryPage(filename, 's');
    expect(nextCursor).toBeNull();
    expect(combined.map((message) => message.id)).toEqual(['m1', 'm2', 'm3']);
    expect(combined[0].content).toEqual([
      { type: 'text', text: publicText },
      {
        type: 'toolRequest',
        id: 't',
        toolCall: {
          status: 'success',
          value: { name: 'read_file', arguments: { path: 'model.step' } },
        },
      },
    ]);
    expect(combined[1].content).toEqual([]);
    expect(combined[2].content).toEqual([{ type: 'text', text: 'original error remains visible' }]);
    expect(combined[0].metadata.messageChannel).toBe('commentary');
    expect(combined[1].metadata.messageChannel).toBeUndefined();
    expect(combined[2].metadata.messageChannel).toBe('final');
    expect(combined[0].metadata.messageError).toBeUndefined();
    expect(combined[2].metadata.messageError).toBe(true);
    expect(JSON.stringify(combined)).not.toContain('PRIVATE_REASONING_SENTINEL');
    expect(fs.readFileSync(filename)).toEqual(original);
    expect(
      db.prepare('SELECT content_json FROM messages WHERE id = 1').get()!.content_json
    ).toContain(privateThought);
  });
});
