const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const os = require('node:os');
const path = require('node:path');
const { redact, providerBase, readNative, identityMatches, assertListener, logDelta, operationLogCursor, actionDeadline, inspectorDiagnostic, nativeHelperFailure, captureFailure, parseArgs } = require('./diagnose.cjs');

function temporary(run) {
  const directory = fs.mkdtempSync(path.join(os.tmpdir(), 'particraft-diagnostic-'));
  try { run(directory); } finally { fs.rmSync(directory, { recursive: true, force: true }); }
}

test('incremental log cursor excludes history, includes Qt failure and stack, handles truncate', () => temporary((directory) => {
  const log = path.join(directory, 'engine.log');
  fs.writeFileSync(log, 'old warning\n');
  const baseline = logDelta(log);
  assert.deepEqual(baseline.diagnostics, []);
  fs.appendFileSync(log, 'normal progress\nTraceback (most recent call last):\n  File "native_results.py", line 1\nRuntimeError: Internal C++ object already deleted.\n');
  const delta = logDelta(log, baseline.cursor);
  assert.equal(delta.from, baseline.to);
  assert.equal(delta.diagnostics.length, 3);
  assert.equal(delta.diagnostics.some((x) => x.includes('old warning')), false);
  fs.writeFileSync(log, 'new fatal\n');
  const reset = logDelta(log, delta.cursor);
  assert.equal(reset.reset, true);
  assert.deepEqual(reset.diagnostics, ['new fatal']);
}));

test('bounded logs report omitted bytes and preserve source cursor', () => temporary((directory) => {
  const log = path.join(directory, 'main.log'); fs.writeFileSync(log, '');
  const baseline = logDelta(log); fs.appendFileSync(log, 'x'.repeat(100) + '\nERROR visible\n');
  const delta = logDelta(log, baseline.cursor, 30);
  assert.ok(delta.omittedBytes > 0); assert.ok(delta.diagnostics.includes('ERROR visible'));
  assert.equal(delta.cursor.offset, fs.statSync(log).size);
}));

test('runtime log first discovered after controlled action includes its first native failure', () => temporary((directory) => {
  const log = path.join(directory, 'new-engine.log');
  fs.writeFileSync(log, 'RuntimeError: new Qt control already deleted\n');
  assert.deepEqual(logDelta(log, operationLogCursor(undefined, true)).diagnostics, []);
  const afterAction = logDelta(log, operationLogCursor(undefined, false));
  assert.deepEqual(afterAction.diagnostics, ['RuntimeError: new Qt control already deleted']);
  assert.equal(afterAction.from, 0);
}));

test('partial flushed errors and tracebacks spanning samples are never skipped', () => temporary((directory) => {
  const log = path.join(directory, 'engine.log'); fs.writeFileSync(log, '');
  let cursor = logDelta(log).cursor;
  fs.appendFileSync(log, 'ER'); let delta = logDelta(log, cursor); cursor = delta.cursor;
  assert.equal(cursor.offset, 0); assert.equal(delta.pendingBytes, 2);
  fs.appendFileSync(log, 'ROR: native failed\nTraceback (most recent call last):\n'); delta = logDelta(log, cursor); cursor = delta.cursor;
  assert.ok(delta.diagnostics.includes('ERROR: native failed'));
  fs.appendFileSync(log, '  File "native.py", line 1\n  dangerous_call()\nRuntimeError: deleted\n');
  delta = logDelta(log, cursor); assert.equal(delta.diagnostics.length, 3);
}));

test('native severity includes arbitrary warnings while excluding Msg/Log and attributing only to runtime', () => temporary((directory) => {
  const log = path.join(directory, 'native-runtime.log'); fs.writeFileSync(log, 'Wrn: historical\n');
  const baseline = logDelta(log);
  assert.deepEqual(baseline.diagnostics, []);
  const message = 'imageFromFramebuffer failed because no context is active';
  fs.appendFileSync(log, `Msg: private chat says ERROR\nLog: warning from ordinary output\nWrn: ${message}\nWrn: ${message}\nErr: 任意原生消息\n continuation\nMsg: private output\n not a diagnostic\n`);
  const delta = logDelta(log, baseline.cursor);
  assert.deepEqual(delta.diagnostics, [message, '任意原生消息\n continuation']);
  assert.equal(delta.nativeDiagnostics[0].count, 2);
  assert.equal(delta.nativeDiagnostics[1].severity, 'error');
  assert.equal(delta.nativeDiagnostics[1].firstOffset, fs.readFileSync(log).indexOf(Buffer.from('Err:')));
  assert.equal(delta.scope, 'shared-native-runtime'); assert.equal(delta.projectAttribution, 'not-established');
  assert.equal(delta.timestampSource, 'observed');
  assert.equal(delta.cursor.offset, fs.statSync(log).size);
}));

test('native partial headers and multiline errors span samples, and Msg ends continuation', () => temporary((directory) => {
  const log = path.join(directory, 'native-runtime.log'); fs.writeFileSync(log, '');
  let cursor = logDelta(log).cursor;
  fs.appendFileSync(log, 'Er'); let delta = logDelta(log, cursor); cursor = delta.cursor;
  assert.equal(cursor.offset, 0); assert.equal(delta.pendingBytes, 2);
  fs.appendFileSync(log, 'r: 原生失败\n'); delta = logDelta(log, cursor); cursor = delta.cursor;
  assert.equal(delta.nativeDiagnostics[0].count, 1);
  fs.appendFileSync(log, '  arbitrary continuation\nExceptionType: actual failure\nLog: done\n private user text\n');
  delta = logDelta(log, cursor);
  assert.deepEqual(delta.diagnostics, ['  arbitrary continuation\nExceptionType: actual failure']);
  assert.equal(delta.nativeDiagnostics[0].continuation, true);
  assert.equal(delta.nativeDiagnostics[0].count, 0);
  assert.equal(delta.nativeDiagnostics[0].continuationCount, 1);
  assert.equal(delta.nativeDiagnostics[0].messageOffset, 0);
  assert.equal(delta.cursor.nativeSeverity, null);
}));

test('native log rotation clears severity and bounded tails discard an untrusted partial line', () => temporary((directory) => {
  const log = path.join(directory, 'native-runtime.log'); fs.writeFileSync(log, '');
  let cursor = logDelta(log).cursor;
  fs.appendFileSync(log, 'Err: previous long native message\n'); cursor = logDelta(log, cursor).cursor;
  fs.writeFileSync(log, 'private\n'); let delta = logDelta(log, cursor);
  assert.equal(delta.reset, true); assert.deepEqual(delta.diagnostics, []);
  cursor = delta.cursor;
  fs.appendFileSync(log, 'x'.repeat(100) + 'Wrn: forged partial\nWrn: visible\n');
  delta = logDelta(log, cursor, 40);
  assert.ok(delta.omittedBytes > 0); assert.ok(delta.skippedPartialLineBytes > 0);
  assert.deepEqual(delta.diagnostics, ['visible']);
  assert.equal(delta.cursor.offset, fs.statSync(log).size);
}));

test('native messages are redacted and bounded with explicit omitted records, new runtime starts at zero', () => temporary((directory) => {
  const log = path.join(directory, 'native-runtime.log');
  fs.writeFileSync(log, Array.from({ length: 25 }, (_, index) => `Wrn: notice ${index}\n`).join('') +
    'Err: token=private-value ' + '字'.repeat(1000) + '\n');
  const delta = logDelta(log, operationLogCursor(undefined, false));
  assert.equal(delta.from, 0); assert.equal(delta.nativeDiagnostics.length, 20);
  assert.equal(delta.omittedMessages, 6);
  const last = delta.nativeDiagnostics.at(-1);
  assert.equal(last.truncated, true); assert.ok(Buffer.byteLength(last.detail) <= 2048);
  assert.equal(last.detail.includes('private-value'), false);
  assert.match(last.detail, /\[REDACTED\]/); assert.match(last.messageHash, /^[a-f0-9]{64}$/);
}));

test('buffered inspector warnings preserve protocol time and are excluded before connection', () => {
  const old = { method: 'Runtime.consoleAPICalled', params: { type: 'warning', timestamp: 1000, args: [{ value: 'historical warning' }] } };
  assert.equal(inspectorDiagnostic(old, 2000), null);
  const live = inspectorDiagnostic({ ...old, params: { ...old.params, timestamp: 3000 } }, 2000);
  assert.equal(live.at, new Date(3000).toISOString()); assert.equal(live.timestampSource, 'protocol');
});

test('timed out controlled action reports unknown outcome instead of suggesting a replay', async () => {
  await assert.rejects(actionDeadline(new Promise(() => {}), 5), (error) => error.name === 'ActionOutcomeUnknown' && /do not automatically replay/.test(error.message));
});

test('redaction preserves OS creation identity while hiding credentials and conversation objects', () => {
  const value = redact({ process_identity: { created_token: '123456789', executable: 'particraft-native.exe' }, token: 'private', messages: [{ text: 'private dialogue' }], error: 'api_key=abc Bearer secret sk-1234567890' });
  assert.equal(value.process_identity.created_token, '123456789');
  assert.equal(value.token, '[REDACTED]'); assert.equal(value.messages, '[REDACTED]');
  assert.ok(!value.error.includes('abc')); assert.ok(!value.error.includes('Bearer secret'));
  const prefixed = redact({ OPENAI_API_KEY: 'ordinary-format-value', DEEPSEEK_API_KEY: 'private', accountPassword: 'private', refreshToken: 'private' });
  assert.ok(Object.values(prefixed).every((value) => value === '[REDACTED]'));
  const quoted = redact('Err: password="alpha beta gamma" API_KEY=synthetic-key secret=\'one \\"two\\" three\'');
  assert.equal(quoted.includes('alpha'), false); assert.equal(quoted.includes('beta'), false);
  assert.equal(quoted.includes('gamma'), false); assert.equal(quoted.includes('synthetic-key'), false);
  assert.equal(quoted.includes('three'), false);
});

test('native helper rejection survives into capture report with structured evidence and redaction', () => {
  const error = nativeHelperFailure({ ok: false, error: 'Native host is not owned by the verified desktop window',
    evidence_path: 'artifacts/native.capture-failed.json', evidence: { reason: 'host_owner_mismatch',
      stage: 'native-window-identity', host_parent: '77', expected_parent_pid: 200,
      failure_frames: [{ path: 'capture-native-geometry-ui.py', line: 143, function: 'product_window' }], token: 'private', error: 'api_key=private' } });
  const report = captureFailure(error);
  assert.equal(report.ok, false);
  assert.match(report.reason, /not owned/);
  assert.equal(report.evidence_path, 'artifacts/native.capture-failed.json');
  assert.equal(report.evidence.reason, 'host_owner_mismatch');
  assert.equal(report.evidence.host_parent, '77');
  assert.equal(report.evidence.failure_frames[0].line, 143);
  assert.equal(report.evidence.token, '[REDACTED]');
  assert.ok(!JSON.stringify(report).includes('private'));
});

test('empty legacy helper error still produces a nonempty diagnostic reason', () => {
  assert.equal(captureFailure(nativeHelperFailure({ ok: false, error: '' })).reason, 'Diagnostic helper rejected the request');
});

test('OS process incarnation and listener owner reject reused PIDs and foreign endpoint', () => {
  const old = { executable: 'C:/particraft-native.exe', created_token: 'old' }, live = { executable: 'C:/particraft-native.exe', created_token: 'new' };
  assert.equal(identityMatches(old, live), false); assert.equal(identityMatches(old, null), false);
  const inventory = { listeners: { 9324: [{ pid: 2, address: '127.0.0.1' }] } };
  assert.throws(() => assertListener(inventory, 9324, 1), /expected PID/);
  assertListener(inventory, 9324, 2);
});

test('native snapshot resolves current provider, never creates missing runtime or dispatches work', () => temporary((directory) => {
  const current = path.join(directory, '.particraft/geometry/current.json'); fs.mkdirSync(path.dirname(current), { recursive: true });
  fs.writeFileSync(current, JSON.stringify({ provider: 'custom/native' }));
  const base = providerBase(directory); assert.match(path.basename(base), /^custom_native-[a-f0-9]{8}$/);
  assert.equal(readNative(directory).available, false); assert.equal(fs.existsSync(base), false);
  fs.mkdirSync(base, { recursive: true }); fs.writeFileSync(path.join(base, 'engine.json'), JSON.stringify({ pid: 99, status: 'ready' }));
  fs.writeFileSync(path.join(base, 'host-ack.json'), JSON.stringify({ results_appearance_error: 'deleted Qt object' }));
  fs.writeFileSync(path.join(base, 'workspace-state.json'), JSON.stringify({ mode: 'post', error: 'field missing', pending: false, job_id: 'job-current', sample_index: 3 }));
  fs.writeFileSync(path.join(base, 'result-state.json'), JSON.stringify({ error: 'decode failed', warnings: ['Rigid pose unavailable; shapes omitted'], rigid_diagnostics: [{ code: 'RIGID_POSE_UNAVAILABLE', body_id: 'plate' }], component: 'xx', enabled: true, playing: false, manifest_revision: 'manifest-current', field_id: 'stress', frame_index: 4, sample_id: 'sample-current', coordinates: { time: 0.4 } }));
  const snapshot = readNative(directory); assert.equal(snapshot.engine.pid, 99); assert.equal(snapshot.hostAck.results_appearance_error, 'deleted Qt object');
  assert.equal(snapshot.workspace.error, 'field missing'); assert.equal(snapshot.workspace.sample_index, 3); assert.equal(snapshot.result.error, 'decode failed');
  assert.deepEqual(snapshot.result, { enabled: true, playing: false, error: 'decode failed', warnings: ['Rigid pose unavailable; shapes omitted'], rigid_diagnostics: [{ code: 'RIGID_POSE_UNAVAILABLE', body_id: 'plate' }], manifest_revision: 'manifest-current', field_id: 'stress', frame_index: 4, sample_id: 'sample-current', coordinates: { time: 0.4 }, component: 'xx' });
  assert.equal(fs.existsSync(path.join(base, 'commands')), false);
}));

test('CLI requires explicit output and explicit action file with bounded observation window', () => {
  assert.throws(() => parseArgs(['snapshot']), /--out/);
  assert.throws(() => parseArgs(['action', '--out', 'artifacts/x']), /action-file/);
  assert.throws(() => parseArgs(['wait', '--out', 'artifacts/x', '--seconds', '61']), /seconds/);
  assert.deepEqual(parseArgs(['wait', '--out', 'artifacts/x', '--seconds', '2', '--focus']).focus, true);
});
