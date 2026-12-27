const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const os = require('node:os');
const path = require('node:path');
const { redact, providerBase, readNative, recentNativeFailures } = require('./diagnose.cjs');

function fixture(run) {
  const root = fs.mkdtempSync(path.join(os.tmpdir(), 'particraft-native-diagnostic-'));
  try {
    const base = providerBase(root);
    fs.mkdirSync(path.join(base, 'tasks'), { recursive: true });
    fs.writeFileSync(path.join(base, 'engine.json'), JSON.stringify({ pid: 99, status: 'ready' }));
    run(root, base);
  } finally { fs.rmSync(root, { recursive: true, force: true }); }
}
const id = (n) => `cad-${String(n).padStart(32, '0')}`;
function receipt(base, n, status, extra = {}) {
  const target = path.join(base, 'tasks', `${id(n)}.json`);
  fs.writeFileSync(target, JSON.stringify({ task_id: id(n), status, completed_at: n, ...extra }));
  fs.utimesSync(target, n, n);
  return target;
}

test('a successful current task does not hide an earlier native failure or traceback location', () => fixture((root, base) => {
  const failed = receipt(base, 1, 'failed', {
    source_path: path.join(root, 'scripts', 'original.py'),
    log_path: path.join(base, 'logs', `${id(1)}.log`),
    error: "'Base.BoundBox' object has no attribute 'Min'",
    traceback: 'Traceback (most recent call last):\n  File "original.py", line 75, in <module>\nAttributeError: Min\n',
    stdout: 'PRIVATE STDOUT', token: 'PRIVATE TOKEN', source: 'PRIVATE SCRIPT', checkpoints: [{ documents: ['PRIVATE SNAPSHOT'] }],
  });
  receipt(base, 2, 'completed');
  const current = path.join(root, '.particraft/geometry/current.json');
  fs.writeFileSync(current, JSON.stringify({ provider: 'native', task_id: id(2) }));
  const before = fs.readFileSync(failed);
  const result = readNative(root);
  assert.equal(result.task.status, 'completed');
  assert.equal(result.recent_failures.items.length, 1);
  const error = result.recent_failures.items[0];
  assert.equal(error.task_id, id(1));
  assert.match(error.traceback, /line 75/);
  assert.match(error.source_path, /original\.py$/);
  assert.equal(error.receipt_path, failed);
  assert.equal(error.checkpoint_count, 1);
  assert.doesNotMatch(JSON.stringify(result), /PRIVATE/);
  assert.deepEqual(fs.readFileSync(failed), before);
  assert.equal(fs.existsSync(path.join(root, 'scripts')), false, 'source script was not read or created');
}));

test('only matching failed native receipts are returned, at most five; cancel is not an error', () => fixture((root, base) => {
  for (let n = 1; n <= 9; n++) receipt(base, n, n === 8 ? 'cancelled' : n === 9 ? 'completed' : 'failed');
  fs.writeFileSync(path.join(base, 'tasks', 'task.json'), '{INVALID UNRELATED PRIVATE FILE');
  fs.writeFileSync(path.join(base, 'tasks', 'cad-invalid.json'), '{INVALID UNRELATED PRIVATE FILE');
  const result = recentNativeFailures(base);
  assert.deepEqual(result.items.map((item) => item.task_id), [7, 6, 5, 4, 3].map(id));
  assert.equal(result.limit, 5);
  assert.equal(result.scanned, 9);
  assert.equal(result.truncated, true);
  assert.deepEqual(result.receipt_read_errors, []);
}));

test('scan is bounded, mixed or malformed receipts are explicit and cannot leak raw JSON', () => fixture((root, base) => {
  for (let n = 1; n <= 70; n++) receipt(base, n, 'completed');
  receipt(base, 71, 'failed', { task_id: id(500) });
  const malformed = path.join(base, 'tasks', `${id(72)}.json`);
  fs.writeFileSync(malformed, '{"private":"DO NOT PRINT THIS JSON" broken}');
  fs.utimesSync(malformed, 72, 72);
  const result = recentNativeFailures(base);
  assert.equal(result.scanned, 64);
  assert.equal(result.truncated, true);
  assert.equal(result.items.length, 0);
  assert.equal(result.receipt_read_errors.length, 2);
  assert.doesNotMatch(JSON.stringify(result), /DO NOT PRINT/);
  assert.equal(result.receipt_read_errors[0].error_type, 'SyntaxError');
}));

test('existing report redaction applies to exception diagnostics and coverage stays explicit', () => fixture((root, base) => {
  receipt(base, 1, 'failed', { error: 'api_key=do-not-print', traceback: 'RuntimeError: Bearer do-not-print' });
  const output = redact(recentNativeFailures(base));
  assert.doesNotMatch(JSON.stringify(output), /do-not-print/);
  assert.match(output.coverage, /not a live inventory of every Qt notification/);
  const source = fs.readFileSync(path.join(__dirname, 'diagnose.cjs'), 'utf8');
  assert.match(source, /Native screenshots cover the verified CAD host rectangle only/);
}));
