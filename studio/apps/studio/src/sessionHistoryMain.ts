import { DatabaseSync } from 'node:sqlite';
import type { Message } from './types/message';
import {
  HISTORY_PAGE_BYTES,
  HISTORY_PAGE_TURNS,
  isUserTurnBoundary,
  type HistoryCursor,
  type HistoryPage,
} from './sessionHistory';

interface HistoryRow {
  id: number;
  message_id: string | null;
  role: Message['role'];
  created_timestamp: number;
  content_json: string;
  metadata_json: string | null;
}

const visible = "coalesce(json_extract(metadata_json, '$.userVisible'), 1) != 0";

/** The display reader owns no migrations, writes, or Agent context. */
export function readHistoryPage(
  filename: string,
  sessionId: string,
  before?: HistoryCursor,
  limits = { turns: HISTORY_PAGE_TURNS, bytes: HISTORY_PAGE_BYTES }
): HistoryPage {
  if (typeof sessionId !== 'string' || !sessionId || sessionId.length > 256)
    throw new Error('Invalid session id');
  if (before && ![before.created, before.rowId, before.snapshotMaxId].every(Number.isSafeInteger))
    throw new Error('Invalid history cursor');
  if (limits.turns < 1 || limits.bytes < 1) throw new Error('Invalid history page limits');
  const db = new DatabaseSync(filename, { readOnly: true });
  try {
    db.exec('BEGIN');
    const session = db.prepare('SELECT * FROM sessions WHERE id = ?').get(sessionId);
    if (!session) throw new Error('Session not found');
    const snapshotMaxId =
      before?.snapshotMaxId ??
      Number(
        db
          .prepare('SELECT coalesce(max(id),0) id FROM messages WHERE session_id = ?')
          .get(sessionId)!.id
      );
    const older = before ? 'AND (created_timestamp < ? OR (created_timestamp = ? AND id < ?))' : '';
    const params = before ? [before.created, before.created, before.rowId] : [];
    const rows = db.prepare(`SELECT id, message_id, role, created_timestamp
      FROM messages WHERE session_id = ? AND id <= ? AND ${visible} ${older}
      ORDER BY created_timestamp DESC, id DESC`);
    // Look ahead for a cursor without fetching the next turn's attachments.
    const contentRow = db.prepare(
      'SELECT content_json, metadata_json FROM messages WHERE id = ? AND session_id = ?'
    );
    const messages: Message[] = [];
    let bytes = 0;
    let turns = 0;
    let completeLength = 0;
    let completeBytes = 0;
    let oldest: HistoryCursor | null = null;
    let hasMore = false;
    for (const raw of rows.iterate(sessionId, snapshotMaxId, ...params)) {
      if (turns >= limits.turns || completeBytes >= limits.bytes) {
        hasMore = true;
        break;
      }
      const header = raw as unknown as HistoryRow;
      const row = { ...header, ...contentRow.get(header.id, sessionId) } as HistoryRow;
      let containsPublicError = false;
      const content = (
        JSON.parse(row.content_json) as Array<
          Message['content'][number] | { type: 'error'; message: string }
        >
      )
        .filter((item) => {
          // This is a display projection only. Provider reasoning remains in
          // the Agent database for protocol continuation, never in renderer IPC.
          if (item.type === 'thinking' || item.type === 'redactedThinking') return false;
          const audience = 'annotations' in item ? item.annotations?.audience : undefined;
          return !Array.isArray(audience) || audience.includes('user');
        })
        .map((item) => {
          if (item.type === 'error') {
            containsPublicError = true;
            return { type: 'text' as const, text: item.message };
          }
          if (item.type !== 'toolResponse' || item.toolResult.status !== 'success') return item;
          const value = item.toolResult.value as {
            content?: Array<{ annotations?: { audience?: string[] } }>;
          };
          if (!Array.isArray(value?.content)) return item;
          return {
            ...item,
            toolResult: {
              ...item.toolResult,
              value: {
                ...value,
                content: value.content.filter(
                  (block) =>
                    !Array.isArray(block.annotations?.audience) ||
                    block.annotations.audience.includes('user')
                ),
              },
            },
          };
        });
      const metadata = {
        userVisible: true,
        agentVisible: true,
        ...JSON.parse(row.metadata_json ?? '{}'),
      };
      const persistedChannel = metadata.operations?.['particraft.publicMessage']?.channel;
      if (persistedChannel === 'commentary' || persistedChannel === 'final') {
        metadata.messageChannel = persistedChannel;
      }
      if (
        containsPublicError ||
        metadata.operations?.['particraft.publicMessage']?.isError === true
      ) {
        metadata.messageError = true;
      }
      const message: Message = {
        id: row.message_id ?? `history-row-${row.id}`,
        role: row.role,
        created: row.created_timestamp,
        content,
        metadata,
      };
      bytes += Buffer.byteLength(JSON.stringify(message));
      if (completeLength && bytes > limits.bytes) {
        // Retry the entire older turn on the next page, including tool rows.
        messages.length = completeLength;
        bytes = completeBytes;
        hasMore = true;
        break;
      }
      messages.push(message);
      if (isUserTurnBoundary(message)) {
        turns++;
        completeLength = messages.length;
        completeBytes = bytes;
        oldest = { created: row.created_timestamp, rowId: row.id, snapshotMaxId };
      }
    }
    const number = (key: string) => Number(session[key] ?? 0);
    const json = (key: string) => (session[key] ? JSON.parse(String(session[key])) : null);
    // Saved confirmation decisions may be hidden from the display. Keep the
    // backend's normal permission/state-machine recovery for that active turn.
    const requiresActivation =
      !before &&
      !!db
        .prepare(
          `SELECT 1 FROM messages WHERE session_id = ?
      AND id >= coalesce((SELECT id FROM messages m WHERE session_id = ? AND role = 'user'
        AND ${visible} AND EXISTS (SELECT 1 FROM json_each(m.content_json) c
          WHERE json_extract(c.value, '$.type') != 'toolResponse')
        ORDER BY created_timestamp DESC, id DESC LIMIT 1), 0)
      AND (instr(content_json, '"actionRequired"') > 0 OR instr(content_json, '"toolConfirmationRequest"') > 0)
      LIMIT 1`
        )
        .get(sessionId, sessionId);
    return {
      messages: messages.reverse(),
      nextCursor: hasMore ? oldest : null,
      bytes,
      oversized: bytes > limits.bytes,
      ...(requiresActivation ? { requiresActivation: true } : {}),
      ...(!before
        ? {
            meta: {
              recipe: json('recipe_json'),
              userRecipeValues: json('user_recipe_values_json'),
            },
            tokenState: {
              inputTokens: number('input_tokens'),
              outputTokens: number('output_tokens'),
              totalTokens: number('total_tokens'),
              accumulatedInputTokens: number('accumulated_input_tokens'),
              accumulatedOutputTokens: number('accumulated_output_tokens'),
              accumulatedTotalTokens: number('accumulated_total_tokens'),
            },
          }
        : {}),
    };
  } finally {
    db.close();
  }
}
