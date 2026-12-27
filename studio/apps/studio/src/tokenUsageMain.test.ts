import { DatabaseSync } from 'node:sqlite';
import fs from 'node:fs';
import os from 'node:os';
import path from 'node:path';
import { afterEach, beforeEach, expect, it } from 'vitest';
import { readTokenUsageSeries } from './tokenUsageMain';

let directory: string;
let filename: string;
let db: DatabaseSync;
const first = 1_799_000_000;

beforeEach(() => {
  directory = fs.mkdtempSync(path.join(os.tmpdir(), 'particraft-token-usage-'));
  filename = path.join(directory, 'sessions.db');
  db = new DatabaseSync(filename);
});

afterEach(() => {
  try {
    db.close();
  } catch {
    // Already closed.
  }
  const resolved = path.resolve(directory);
  if (
    path.dirname(resolved).toLowerCase() !== path.resolve(os.tmpdir()).toLowerCase() ||
    !path.basename(resolved).startsWith('particraft-token-usage-')
  )
    throw new Error('Unexpected test directory');
  fs.rmSync(resolved, { recursive: true, force: true, maxRetries: 5, retryDelay: 50 });
});

it('aggregates recorded usage by timestamp and model, without inherited totals or fabricated zeroes', () => {
  db.exec(`CREATE TABLE usage_ledger (created_timestamp INTEGER, model TEXT,
    input_tokens INTEGER, output_tokens INTEGER, total_tokens INTEGER, cost_source TEXT)`);
  const insert = db.prepare('INSERT INTO usage_ledger VALUES (?,?,?,?,?,?)');
  insert.run(first - 1, 'model-a', 10, 10, 20, null);
  insert.run(first, 'model-a', null, null, 10, 'estimated');
  insert.run(first + 1, 'model-a', 4, 3, null, null);
  insert.run(first + 60, 'model-b', 0, 0, null, null);
  insert.run(first + 61, 'model-b', 20, null, null, null);
  insert.run(first + 62, null, 10, 5, 15, null);
  insert.run(first + 63, null, 300, 100, 400, 'carried_forward');
  insert.run(first + 120, 'model-a', 10, 10, 20, null);

  expect(readTokenUsageSeries(filename, [first, first + 60, first + 120])).toEqual([
    { model: 'model-a', totals: [17, null] },
    { model: null, totals: [null, 15] },
    { model: 'model-b', totals: [null, 0] },
  ]);
});

it('handles an older database and rejects invalid or unbounded renderer requests', () => {
  expect(readTokenUsageSeries(filename, [first, first + 60])).toEqual([]);
  expect(() => readTokenUsageSeries(filename, [first, first])).toThrow('Invalid');
  expect(() => readTokenUsageSeries(filename, [first, first + 400 * 86400])).toThrow('Invalid');
});


it('only uses current session attribution when the historical model matches', () => {
  db.exec(`CREATE TABLE usage_ledger (session_id TEXT, created_timestamp INTEGER, model TEXT,
    input_tokens INTEGER, output_tokens INTEGER, total_tokens INTEGER, cost_source TEXT);
    CREATE TABLE sessions (id TEXT PRIMARY KEY, provider_name TEXT, model_config_json TEXT,
      input_tokens INTEGER, output_tokens INTEGER, total_tokens INTEGER);
    INSERT INTO sessions (id, provider_name, model_config_json) VALUES
      ('A', 'openai', '{"model_name":"shared"}'), ('B', 'chatgpt_codex', '{"model_name":"shared"}');`);
  const insert = db.prepare('INSERT INTO usage_ledger VALUES (?,?,?,?,?,?,?)');
  insert.run('A', first, 'shared', 3, 2, null, null);
  insert.run('B', first, 'shared', 10, 2, null, null);
  insert.run('A', first, 'previous', 2, 1, null, null);
  expect(readTokenUsageSeries(filename, [first, first + 60])).toEqual([
    { model: 'previous', totals: [3] },
    { model: 'shared', provider: 'chatgpt_codex', totals: [12] },
    { model: 'shared', provider: 'openai', totals: [5] },
  ]);
});

it('separates estimated input, reported zero and mixed buckets', () => {
  db.exec(`CREATE TABLE usage_ledger (created_timestamp INTEGER, model TEXT,
    input_tokens INTEGER, output_tokens INTEGER, total_tokens INTEGER, cost_source TEXT,
    est_input_tokens INTEGER)`);
  const add = db.prepare('INSERT INTO usage_ledger VALUES (?, ?, 0, 0, ?, ?, ?)');
  add.run(first, 'a', 0, 'estimated', 337);
  add.run(first + 60, 'a', 0, 'provider_reported', 200);
  add.run(first + 120, 'a', 23, 'provider_reported', 100);
  add.run(first + 120, 'a', 0, 'estimated', 40);
  expect(readTokenUsageSeries(filename, [first, first + 60, first + 120, first + 180])).toEqual([
    { model: 'a', totals: [null, 0, 23], estimatedInputs: [337, null, 40] },
  ]);
});
