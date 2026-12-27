const assert = require('node:assert/strict');
const { test } = require('node:test');
const { toolSummary, responseSummary, auditExecutionSource } = require('./lib/native-message-summary.cjs');
const fs = require('node:fs');
const os = require('node:os');
const path = require('node:path');
const crypto = require('node:crypto');

test('a real malformed-arguments error without value preserves the diagnostic and request identity', () => {
  const error = '-32603: -32602: The model produced malformed tool arguments.';
  assert.deepEqual(toolSummary({ requestId: 'invalid-1', status: 'error', error }), {
    id: 'invalid-1', name: null, malformedRequest: true, requestStatus: 'error', error,
  });
  assert.equal(toolSummary(undefined).malformedRequest, true);
  assert.equal(toolSummary({ status: 'success' }).malformedRequest, true);
});

test('valid wrapped and legacy calls preserve frozen-source and path evidence', () => {
  const value = { name: 'run_native_geometry', arguments: { source_path: 'scripts/actual-task.py' } };
  assert.equal(toolSummary(value).sourcePath, 'scripts/actual-task.py');
  assert.equal(toolSummary({ status: 'success', value }).name, 'run_native_geometry');
  assert.equal(toolSummary({ name: 'run_native_geometry', arguments: { source: 'actual task source' } }).source.bytes, 18);
});

test('response errors and incomplete/null/nonobject JSON content do not interrupt observation', () => {
  assert.equal(responseSummary({ status: 'error', error: 'actual error' }).error, 'actual error');
  assert.equal(responseSummary({ status: 'error', error: 'actual error' }).isError, true);
  for (const value of [undefined, null, { status: 'success' }, { status: 'success', value: {} }]) {
    assert.equal(responseSummary(value).malformedResponse, true);
  }
  const summary = responseSummary({ status: 'success', value: { content: [null,
    { type: 'text', text: 'null' }, { type: 'text', text: '"text"' },
    { type: 'text', text: '{"ok":false,"error":"Task failed","task":{"task_id":"task-1","status":"failed"}}' },
  ], isError: true } });
  assert.equal(summary.isError, true);
  assert.equal(summary.receipts.length, 1);
  assert.equal(summary.receipts[0].taskId, 'task-1');
  assert.equal(summary.receipts[0].error, 'Task failed');
});

test('execution audit hashes frozen bytes rather than the editable original source', () => {
  const directory = fs.mkdtempSync(path.join(os.tmpdir(), 'particraft-message-audit-'));
  const frozen = path.join(directory, 'frozen.txt');
  const original = path.join(directory, 'original.txt');
  try {
    fs.writeFileSync(frozen, 'actual execution bytes\r\n');
    fs.writeFileSync(original, 'edited later');
    const sha = crypto.createHash('sha256').update(fs.readFileSync(frozen)).digest('hex');
    const task = { execution_source_path: frozen, execution_source_sha256: sha, source_path: original };
    assert.equal(auditExecutionSource(task).verified, true);
    fs.writeFileSync(frozen, 'changed bytes');
    assert.equal(auditExecutionSource(task).verified, false);
    assert.equal(auditExecutionSource({ source_path: original }).verified, false);
  } finally {
    fs.unlinkSync(frozen);
    fs.unlinkSync(original);
    fs.rmdirSync(directory);
  }
});
