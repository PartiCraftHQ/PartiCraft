/* Local development diagnostics. Connects to the supervised app; never launches it. */
const fs = require('node:fs');
const path = require('node:path');
const crypto = require('node:crypto');
const { execFile } = require('node:child_process');
const REPO = path.resolve(__dirname, '../..');
const readJson = (file, fallback = null) => { try { return JSON.parse(fs.readFileSync(file, 'utf8').replace(/^\uFEFF/, '')); } catch (e) { if (e.code === 'ENOENT') return fallback; throw e; } };
const samePath = (a, b) => typeof a === 'string' && typeof b === 'string' && path.resolve(a).toLowerCase() === path.resolve(b).toLowerCase();
const within = (root, file) => { const p = path.relative(root, file); return !p.startsWith('..') && !path.isAbsolute(p); };
const delay = (ms) => new Promise((resolve) => setTimeout(resolve, ms));

function redact(value, key = '', depth = 0) {
  if (key === 'created_token') return value;
  if (/(?:api[_-]?key|token|authorization|password|secret)/i.test(key) || /^(messages?|conversation|prompt|content|environment|env)$/i.test(key)) return '[REDACTED]';
  if (depth > 12) return '[DEPTH LIMIT]';
  if (typeof value === 'string') return value
    .replace(/\bBearer\s+[^\s"'<>]+/gi, 'Bearer [REDACTED]')
    .replace(/\bsk-[a-zA-Z0-9_-]{8,}/g, '[REDACTED]')
    .replace(/((?:api[_-]?key|access[_-]?token|refresh[_-]?token|authorization|password|secret|token)["']?\s*[:=]\s*)(["'])(?:\\.|(?!\2)[^\\\r\n])*\2/gi, '$1$2[REDACTED]$2')
    .replace(/((?:api[_-]?key|access[_-]?token|refresh[_-]?token|authorization|password|secret|token)["']?\s*[:=]\s*["']?)[^\s,"'&}\r\n]+/gi, '$1[REDACTED]')
    .replace(/(https?:\/\/)[^\s/@]+:[^\s/@]+@/g, '$1[REDACTED]@').slice(0, 16000);
  if (Array.isArray(value)) return value.slice(0, 1000).map((x) => redact(x, '', depth + 1));
  if (value && typeof value === 'object') return Object.fromEntries(Object.entries(value).map(([k, v]) => [k, redact(v, k, depth + 1)]));
  return value;
}

function providerBase(directory) {
  const current = readJson(path.join(directory, '.particraft/geometry/current.json'), {});
  const provider = current.provider || 'native';
  if (typeof provider !== 'string' || !provider) throw Error('Invalid current native provider');
  const name = provider.replace(/[^a-zA-Z0-9_-]/g, '_').slice(0, 60);
  return path.join(directory, '.particraft/geometry/providers', `${name}-${crypto.createHash('sha256').update(provider).digest('hex').slice(0, 8)}`);
}


function nativeTaskDiagnostic(task, receiptPath) {
  if (!task || typeof task !== 'object') return null;
  const diagnostic = Object.fromEntries(['task_id', 'status', 'started_at', 'completed_at',
    'source_path', 'log_path', 'error', 'traceback'].filter((key) => Object.hasOwn(task, key)).map((key) => [key, task[key]]));
  diagnostic.receipt_path = receiptPath;
  diagnostic.checkpoint_count = task.checkpoints?.length;
  // Native receipts remain authoritative. Never load the user's Python source,
  // stdout stream, engineering snapshots, or unrelated task.json files here.
  return diagnostic;
}

function recentNativeFailures(base, limit = 5, scanLimit = 64) {
  const directory = path.join(base, 'tasks');
  let entries;
  try { entries = fs.readdirSync(directory, { withFileTypes: true }); }
  catch (error) { if (error.code === 'ENOENT') return { items: [], scanned: 0, scan_limit: scanLimit, limit, truncated: false }; throw error; }
  const files = entries.filter((entry) => entry.isFile() && !entry.isSymbolicLink() && /^cad-[0-9a-f]{32}\.json$/.test(entry.name))
    .map((entry) => { const filename = path.join(directory, entry.name); return { filename, mtime: fs.statSync(filename).mtimeMs }; })
    .sort((a, b) => b.mtime - a.mtime || a.filename.localeCompare(b.filename));
  const items = [], errors = [];
  let scanned = 0;
  for (const file of files.slice(0, scanLimit)) {
    scanned++;
    try {
      const task = readJson(file.filename);
      if (task?.status !== 'failed') continue;
      // The filename and embedded identity must agree, so a different receipt
      // cannot be attributed to a native report from this project/provider.
      if (path.basename(file.filename) !== `${task.task_id}.json`) {
        errors.push({ receipt_path: file.filename, error: 'Native task receipt identity mismatch' });
        continue;
      }
      items.push(nativeTaskDiagnostic(task, file.filename));
    } catch (error) { errors.push({ receipt_path: file.filename, error_type: error.name, error: 'Native task receipt could not be read' }); }
  }
  items.sort((a, b) => (b.completed_at || b.started_at || 0) - (a.completed_at || a.started_at || 0));
  return { items: items.slice(0, limit), scanned, scan_limit: scanLimit, limit,
    truncated: files.length > scanLimit || items.length > limit, receipt_read_errors: errors,
    coverage: 'Retained failed task receipts in the selected project/provider; not a live inventory of every Qt notification.' };
}

function readNative(directory) {
  if (!directory) return { available: false, reason: 'No conversation/project directory selected' };
  const base = providerBase(directory);
  const projectEngine = readJson(path.join(base, 'engine.json'));
  if (!projectEngine) return { available: false, base, reason: 'No native engine receipt; no recovery was attempted' };
  let engine = { ...projectEngine }, runtimeBase;
  if (engine.runtime_base) {
    const allowed = path.join(REPO, '.local/data/native-geometry');
    const candidate = path.resolve(engine.runtime_base);
    if (!within(allowed, candidate) || !/^native-[0-9a-f]{16}$/.test(path.relative(allowed, candidate))) throw Error('Untrusted shared native runtime path');
    runtimeBase = candidate;
    const shared = readJson(path.join(candidate, 'engine.json'));
    if (!shared || shared.runtime_id !== engine.runtime_id || shared.provider !== engine.provider) return { available: false, base, runtimeBase, reason: 'Shared native runtime identity no longer matches project receipt' };
    for (const key of ['pid', 'status', 'native_window', 'host_window', 'hosting_mode', 'started_at', 'process_identity', 'active_directory', 'context_generation', 'error']) {
      if (Object.hasOwn(shared, key)) engine[key] = shared[key];
    }
  }
  const current = readJson(path.join(directory, '.particraft/geometry/current.json'), {});
  const taskId = current.task_id;
  if (taskId && !/^cad-[a-f0-9]{32}$/.test(taskId)) throw Error('Invalid native task id');
  const task = taskId ? readJson(path.join(base, 'tasks', `${taskId}.json`)) : null;
  const document = readJson(path.join(base, 'document.json'));
  const workspace = readJson(path.join(base, 'workspace-state.json'));
  return { available: true, base, runtimeBase, engine,
    task: nativeTaskDiagnostic(task, taskId ? path.join(base, 'tasks', `${taskId}.json`) : undefined),
    recent_failures: recentNativeFailures(base),
    document: document && { revision: document.revision, active_document: document.active_document, documents: document.documents?.map((d) => ({ name: d.name, path: d.path, object_count: d.objects?.length ?? d.features?.length, objects: (d.objects || d.features || []).map((o) => ({ name: o.name, type: o.type || o.type_id, label: o.label })).slice(0, 500) })) },
    workspace: workspace && Object.fromEntries(['mode', 'runtime_id', 'directory', 'active_directory', 'context_generation', 'revision', 'request_id', 'error', 'pending', 'available', 'job_id', 'field', 'component', 'sample_index', 'time', 'catalog_path', 'dataset_id'].filter((key) => Object.hasOwn(workspace, key)).map((key) => [key, workspace[key]])),
    result: (() => { const result = readJson(path.join(base, 'result-state.json')); return result && Object.fromEntries(['available', 'enabled', 'playing', 'error', 'warnings', 'rigid_diagnostics', 'pending', 'job_id', 'requested_job_id', 'catalog_path', 'dataset_id', 'manifest_revision', 'field_id', 'frame_index', 'sample_id', 'coordinates', 'field_label', 'unit', 'range_scope', 'total_count', 'displayed_count', 'appearance_motion', 'appearance_objects', 'decoded_sequence_cached', 'selection', 'export', 'field', 'component', 'sample_index', 'time', 'revision', 'runtime_id', 'directory'].filter((key) => Object.hasOwn(result, key)).map((key) => [key, result[key]])); })(),
    host: readJson(path.join(base, 'host.json')), hostAck: readJson(path.join(base, 'host-ack.json')),
  };
}

function identityMatches(expected, actual) {
  return Boolean(expected && actual && expected.created_token === actual.created_token && samePath(expected.executable, actual.executable));
}

function assertListener(inventory, port, expectedPid) {
  const rows = inventory.listeners[String(port)] || [];
  if (!rows.some((r) => r.pid === expectedPid && ['127.0.0.1', '0.0.0.0'].includes(r.address)) || rows.some((r) => r.pid !== expectedPid && ['127.0.0.1', '0.0.0.0'].includes(r.address))) throw Error(`TCP ${port} is not exclusively owned by expected PID ${expectedPid}`);
}

function nativeLogDiagnostics(data, start, previous, observedAt) {
  // The native console supplies severity even when the message itself
  // has no word such as "warning". Msg/Log output is deliberately excluded.
  const groups = new Map(), messageLimit = 2048, groupLimit = 20;
  let severity = previous?.nativeSeverity || null, messageOffset = previous?.nativeMessageOffset ?? start;
  let current = null, position = start, omittedMessages = 0;
  const flush = () => {
    if (!current) return;
    const message = current.lines.join('\n');
    const messageHash = crypto.createHash('sha256').update(message).digest('hex');
    const key = `${current.severity}:${current.continuation}:${messageHash}`;
    let group = groups.get(key);
    if (!group) {
      const redacted = Buffer.from(redact(message));
      let detail = redacted.subarray(0, messageLimit).toString('utf8');
      if (redacted.length > messageLimit) detail = detail.replace(/\uFFFD$/, '');
      group = { severity: current.severity, detail, messageHash,
        truncated: redacted.length > messageLimit || Buffer.byteLength(message) > 16000,
        count: 0, continuationCount: 0, continuation: current.continuation,
        firstOffset: current.from, lastOffset: current.from, to: current.to,
        messageOffset: current.messageOffset, observedAt, timestampSource: 'observed' };
      groups.set(key, group);
    }
    if (current.continuation) group.continuationCount++; else group.count++;
    group.lastOffset = current.from; group.to = current.to;
    // Keep the most recently encountered groups, with explicit omission counts.
    groups.delete(key); groups.set(key, group);
    if (groups.size > groupLimit) {
      const oldest = groups.keys().next().value, dropped = groups.get(oldest);
      omittedMessages += dropped.count + dropped.continuationCount;
      groups.delete(oldest);
    }
    current = null;
  };
  for (const rawLine of data.toString('utf8').split(/(?<=\n)/)) {
    if (!rawLine) continue;
    const from = position; position += Buffer.byteLength(rawLine);
    const line = rawLine.replace(/\r?\n$/, '');
    const header = /^(Wrn|Err|Log|Msg):\s?(.*)$/.exec(line);
    if (header) {
      flush();
      severity = header[1] === 'Wrn' ? 'warning' : header[1] === 'Err' ? 'error' : null;
      messageOffset = from;
      if (severity) current = { severity, messageOffset, from, to: position, continuation: false, lines: [header[2]] };
    } else if (severity) {
      if (!current) current = { severity, messageOffset, from, to: position, continuation: true, lines: [] };
      current.lines.push(line); current.to = position;
    }
  }
  flush();
  const records = [...groups.values()];
  return { records, omittedMessages, nativeSeverity: severity, nativeMessageOffset: messageOffset };
}

function logDelta(file, previous, maxBytes = 256 * 1024) {
  let stat;
  try { stat = fs.statSync(file); } catch (e) { if (e.code === 'ENOENT') return { source: file, missing: true, diagnostics: [], cursor: null }; throw e; }
  const fingerprint = `${stat.dev}:${stat.ino}:${stat.birthtimeMs}`;
  const reset = previous && (previous.fingerprint !== fingerprint || previous.offset > stat.size);
  // First connection establishes a baseline. An explicit prior cursor observes all new bytes.
  let start = previous && !reset ? previous.offset : previous ? 0 : stat.size;
  const omittedBytes = Math.max(0, stat.size - start - maxBytes);
  start += omittedBytes;
  const data = Buffer.alloc(stat.size - start), handle = fs.openSync(file, 'r');
  try { fs.readSync(handle, data, 0, data.length, start); } finally { fs.closeSync(handle); }
  // Never advance past a partially flushed line; its prefix can contain the
  // only error marker. Persist trace continuation across successive samples.
  const completeLength = data.lastIndexOf(10) + 1;
  if (path.basename(file).toLowerCase() === 'native-runtime.log') {
    // A bounded tail can start in the middle of a line: never reinterpret it
    // as a severity header or inherit a level across omitted bytes/rotation.
    const skipped = omittedBytes ? Math.max(0, data.indexOf(10) + 1) : 0;
    const observedAt = new Date().toISOString();
    const parsed = nativeLogDiagnostics(data.subarray(skipped, completeLength), start + skipped,
      !reset && !omittedBytes ? previous : null, observedAt);
    return { source: file, from: start, to: start + completeLength,
      pendingBytes: data.length - completeLength, reset: Boolean(reset), omittedBytes,
      skippedPartialLineBytes: skipped, diagnostics: parsed.records.map((record) => record.detail),
      nativeDiagnostics: parsed.records, omittedMessages: parsed.omittedMessages,
      scope: 'shared-native-runtime', projectAttribution: 'not-established',
      observedAt, timestampSource: 'observed',
      cursor: { fingerprint, offset: start + completeLength,
        nativeSeverity: parsed.nativeSeverity, nativeMessageOffset: parsed.nativeMessageOffset } };
  }
  const lines = data.subarray(0, completeLength).toString('utf8').split(/\r?\n/), diagnostics = [];
  if (lines.at(-1) === '') lines.pop();
  let inTrace = !reset && Boolean(previous?.inTrace);
  for (const line of lines) {
    const diagnostic = /error|exception|traceback|warning|\bwarn\b|fatal|access violation|already deleted|segmentation/i.test(line);
    if (diagnostic || (inTrace && (/^\s+/.test(line) || /^\w*(Error|Exception):/.test(line)))) diagnostics.push(redact(line));
    inTrace = diagnostic || (inTrace && /^\s+/.test(line));
  }
  return { source: file, from: start, to: start + completeLength, pendingBytes: data.length - completeLength, reset: Boolean(reset), omittedBytes, diagnostics, cursor: { fingerprint, offset: start + completeLength, inTrace } };
}

function operationLogCursor(previous, initialSample) {
  return previous || (!initialSample ? { fingerprint: 'newly-discovered-during-operation', offset: 0 } : undefined);
}

class ActionOutcomeUnknown extends Error {
  constructor() { super('Action timed out; outcome is unknown and the application operation may still be running. Inspect current state; do not automatically replay this action.'); this.name = 'ActionOutcomeUnknown'; }
}

function actionDeadline(promise, timeoutMs) {
  let timer;
  return Promise.race([promise, new Promise((_, reject) => { timer = setTimeout(() => reject(new ActionOutcomeUnknown()), timeoutMs); })]).finally(() => clearTimeout(timer));
}

function inspectorDiagnostic(message, connectedAt) {
  const params = message.params || {};
  let type, detail;
  if (message.method === 'Runtime.exceptionThrown') { type = 'exception'; detail = params.exceptionDetails; }
  else if (message.method === 'Runtime.consoleAPICalled' && ['error', 'warning', 'assert'].includes(params.type)) { type = params.type; detail = params.args?.map((a) => a.value ?? a.description); }
  else return null;
  const timestamp = Number(params.timestamp);
  // Runtime.enable replays buffered console messages. Their original time,
  // not their arrival on this connection, decides whether they are new.
  if (Number.isFinite(timestamp) && timestamp > 0 && timestamp < connectedAt) return null;
  return { at: Number.isFinite(timestamp) && timestamp > 0 ? new Date(timestamp).toISOString() : null, observedAt: new Date().toISOString(), source: 'electron-main-inspector', type, detail: redact(detail), timestampSource: timestamp > 0 ? 'protocol' : 'not-provided' };
}

function nativeHelperFailure(response) {
  const error = Error(redact(response.error || 'Diagnostic helper rejected the request'));
  if (response.evidence_path) error.evidence_path = redact(response.evidence_path);
  if (response.evidence) error.evidence = redact(response.evidence);
  return error;
}

function captureFailure(error) {
  return { ok: false, reason: redact(error.message || error.name || 'Native capture failed'),
    ...(error.evidence_path ? { evidence_path: redact(error.evidence_path) } : {}),
    ...(error.evidence ? { evidence: redact(error.evidence) } : {}) };
}

async function nativeHelper(command, request) {
  const python = path.join(REPO, '.local/tools/python-builder/python.exe');
  return new Promise((resolve, reject) => {
    const child = execFile(python, ['-X', 'utf8', '-I', path.join(__dirname, 'diagnostic-native.py'), command], { windowsHide: true, timeout: 20000, maxBuffer: 2 * 1024 * 1024 }, (error, stdout, stderr) => {
      let response; try { response = JSON.parse(stdout); } catch { return reject(Error(`Diagnostic helper failed: ${redact(stderr || error?.message || 'invalid JSON')}`)); }
      if (!response.ok) reject(nativeHelperFailure(response)); else resolve(response.result);
    });
    child.stdin.end(JSON.stringify(request));
  });
}

async function connectInspector(endpoint, events) {
  const connectedAt = Date.now();
  const targets = await (await fetch(`${endpoint}/json/list`, { signal: AbortSignal.timeout(5000) })).json();
  if (targets.length !== 1 || !targets[0].webSocketDebuggerUrl) throw Error('Main inspector target is ambiguous or unavailable');
  const wsUrl = new URL(targets[0].webSocketDebuggerUrl);
  if (!['127.0.0.1', 'localhost'].includes(wsUrl.hostname)) throw Error('Main inspector must remain on loopback');
  const socket = new WebSocket(wsUrl);
  await new Promise((resolve, reject) => { socket.addEventListener('open', resolve, { once: true }); socket.addEventListener('error', reject, { once: true }); });
  let nextId = 0;
  const pending = new Map();
  socket.addEventListener('message', (event) => {
    const message = JSON.parse(event.data);
    if (message.id) { const waiter = pending.get(message.id); if (waiter) { pending.delete(message.id); clearTimeout(waiter.timer); message.error ? waiter.reject(Error(message.error.message)) : waiter.resolve(message.result); } }
    else { const diagnostic = inspectorDiagnostic(message, connectedAt); if (diagnostic) events.push(diagnostic); }
  });
  const send = (method, params = {}, timeoutMs = 15000) => new Promise((resolve, reject) => {
    const id = ++nextId, timer = setTimeout(() => { pending.delete(id); reject(Error(`Inspector ${method} timed out`)); }, timeoutMs);
    pending.set(id, { resolve, reject, timer }); socket.send(JSON.stringify({ id, method, params }));
  });
  const evaluate = async (expression, timeoutMs = 15000) => {
    if (typeof expression !== 'string' || !expression.trim()) throw Error('Main evaluation needs a nonempty expression');
    // Node inspector does not expose the bundle's module-local require.
    const wrapped = `(async () => { const require = process.getBuiltinModule('module').createRequire(process.cwd() + '/package.json'); return await eval(${JSON.stringify(expression)}); })()`;
    const result = await send('Runtime.evaluate', { expression: wrapped, returnByValue: true, awaitPromise: true }, timeoutMs);
    if (result.exceptionDetails) throw Error(result.exceptionDetails.exception?.description || result.exceptionDetails.text);
    return result.result?.value;
  };
  await send('Runtime.enable');
  return { evaluate, close: () => { for (const p of pending.values()) { clearTimeout(p.timer); p.reject(Error('Inspector closed')); } pending.clear(); socket.close(); } };
}

const MAIN_SNAPSHOT = `(() => { const {app,BrowserWindow}=require('electron'); return {pid:process.pid,executable:process.execPath,cwd:process.cwd(),appPath:app.getAppPath(),cdpPort:app.commandLine.getSwitchValue('remote-debugging-port'),windows:BrowserWindow.getAllWindows().map(w=>({id:w.id,url:w.webContents.getURL(),visible:w.isVisible(),focused:w.isFocused(),minimized:w.isMinimized(),rendererPid:w.webContents.getOSProcessId()}))}; })()`;

async function rendererSnapshot(page, requestedSession) {
  return page.evaluate(async (requested) => {
    const url = new URL(location.href), fragment = new URLSearchParams(url.hash.split('?')[1] || '');
    const sessionId = fragment.get('resumeSessionId') || url.searchParams.get('resumeSessionId');
    if (requested && sessionId !== requested) throw Error('Renderer conversation no longer matches requested session');
    const config = window.electron?.getConfig?.() || {};
    let state;
    if (sessionId) {
      const { acpChatSessionStore } = await import('/src/acp/chatSessionStore.ts');
      const snapshot = acpChatSessionStore.getSnapshot(sessionId);
      if (snapshot) state = { chatState: snapshot.chatState, activePrompt: Boolean(snapshot.activePromptAttemptId), activeRunId: snapshot.activeRunId, workingDirectory: snapshot.session?.working_dir, messageCount: snapshot.messages?.length, loadError: snapshot.sessionLoadError };
    }
    let workspace;
    try { workspace = JSON.parse(localStorage.getItem(`mpm-studio.workspace.v2.${sessionId}`) || 'null'); } catch {}
    return { url: location.href, sessionId, state, workingDirectory: state?.workingDirectory || config.PARTICRAFT_WORKING_DIR || config.REQUEST_DIR, workspace, visibility: document.visibilityState, focused: document.hasFocus() };
  }, requestedSession || null);
}

function parseArgs(argv) {
  const options = { command: argv[0] || 'snapshot', seconds: 1, interval: 1000 };
  const flags = new Map([['--out', 'out'], ['--directory', 'directory'], ['--session-id', 'sessionId'], ['--cursor', 'cursor'], ['--seconds', 'seconds'], ['--interval', 'interval'], ['--action-file', 'actionFile'], ['--action-timeout-ms', 'actionTimeoutMs'], ['--main-port', 'mainPort'], ['--operation-id', 'operationId'], ['--url-marker', 'urlMarker']]);
  for (let index = 1; index < argv.length; index++) {
    const flag = argv[index];
    if (['--focus', '--no-capture', '--allow-busy'].includes(flag)) options[flag.slice(2).replace(/-([a-z])/g, (_, c) => c.toUpperCase())] = true;
    else { const key = flags.get(flag); if (!key || !argv[index + 1] || argv[index + 1].startsWith('--')) throw Error(`Unknown or incomplete argument ${flag}`); options[key] = argv[++index]; }
  }
  if (!['snapshot', 'wait', 'action'].includes(options.command)) throw Error('Use snapshot, wait, or action');
  if (!options.out) throw Error('--out is required and must name a new artifact directory');
  options.seconds = Number(options.seconds); options.interval = Number(options.interval);
  if (!Number.isFinite(options.seconds) || options.seconds < 0 || options.seconds > 60 || options.interval < 100 || options.interval > 10000) throw Error('Use 0–60 seconds and a 100–10000 ms interval');
  options.actionTimeoutMs = Number(options.actionTimeoutMs || 60000);
  if (!Number.isFinite(options.actionTimeoutMs) || options.actionTimeoutMs < 100 || options.actionTimeoutMs > 60000) throw Error('Use an action timeout between 100 and 60000 ms');
  if (options.command === 'action' && !options.actionFile) throw Error('action requires --action-file');
  return options;
}

async function diagnose(options) {
  const operationId = options.operationId || crypto.randomUUID();
  if (!/^[a-zA-Z0-9_-]{1,100}$/.test(operationId)) throw Error('Invalid operation id');
  const out = path.resolve(options.out);
  if (!within(REPO, out) || fs.existsSync(out)) throw Error('--out must be a new directory inside this checkout');
  fs.mkdirSync(out, { recursive: true });
  const report = { schema: 'particraft-development-diagnostic/v1', operationId, command: options.command, startedAt: new Date().toISOString(), ok: false, events: [], observations: [], logs: [], captures: [], limitations: ['Renderer/main inspector events cover this connection only; disconnected intervals are not observed.', 'Only warning/error log lines and stack continuations are copied; full source logs stay in place.', 'Operation success is not business acceptance.', 'Native screenshots cover the verified CAD host rectangle only; independent Qt reports/dialogs are not guaranteed visible. Retained task failures are reported separately.'] };
  let main, browser, page, session, sessionIdentity, baseline = {}, cursor = { schema: 'particraft-diagnostic-cursor/v1', logs: {} };
  const save = () => fs.writeFileSync(path.join(out, 'report.json'), JSON.stringify(redact(report), null, 2));
  try {
    session = readJson(path.join(REPO, '.local/data/logs/dev-session.json'));
    if (!session || session.state !== 'running' || !samePath(session.desktopRoot, path.join(REPO, 'apps/studio'))) throw Error('No running supervised development session for this checkout');
    const inspectorPort = Number(options.mainPort || 9229), rendererPort = Number(new URL(session.devServerUrl).port || 80);
    if (!['127.0.0.1', 'localhost'].includes(new URL(session.devServerUrl).hostname)) throw Error('Renderer development URL is not loopback');
    const inventory = await nativeHelper('inspect', { pids: [session.supervisorPid, session.electronPid], ports: [inspectorPort, rendererPort] });
    const electron = inventory.processes[String(session.electronPid)], supervisor = inventory.processes[String(session.supervisorPid)];
    if (!electron || !supervisor || !samePath(electron.executable, path.join(REPO, 'node_modules/electron/dist/electron.exe')) || !samePath(supervisor.executable, path.join(REPO, '.local/tools/node/node.exe'))) throw Error('Development process executable identity mismatch');
    if (electron.created_at > Date.parse(session.updatedAt) / 1000 + 2 || supervisor.created_at > electron.created_at) throw Error('Development process creation times contradict session receipt');
    assertListener(inventory, inspectorPort, session.electronPid); assertListener(inventory, rendererPort, session.supervisorPid);
    sessionIdentity = { supervisorPid: session.supervisorPid, electronPid: session.electronPid, supervisor, electron, devServerUrl: session.devServerUrl };
    report.session = sessionIdentity;
    const prior = options.cursor ? readJson(path.resolve(options.cursor)) : null;
    if (options.cursor && !prior) throw Error('Requested cursor file does not exist');
    if (prior && !identityMatches(prior.session?.electron, electron)) throw Error('Cursor belongs to another Electron process incarnation');
    baseline = prior?.logs || {};
    // Establish identities/offsets for pre-existing shared logs, including a
    // runtime which the explicit action may select later in this operation.
    const runtimeRoot = path.join(REPO, '.local/data/native-geometry');
    if (!prior && fs.existsSync(runtimeRoot)) for (const entry of fs.readdirSync(runtimeRoot, { withFileTypes: true })) {
      if (entry.isDirectory() && /^native-[0-9a-f]{16}$/.test(entry.name)) for (const name of ['engine.log', 'native-fault.log', 'native-runtime.log']) {
        const filename = path.join(runtimeRoot, entry.name, name);
        if (!baseline[filename]) { const delta = logDelta(filename); if (delta.cursor) baseline[filename] = delta.cursor; }
      }
    }
    cursor.logs = { ...baseline };
    main = await connectInspector(`http://127.0.0.1:${inspectorPort}`, report.events);
    const mainState = await main.evaluate(MAIN_SNAPSHOT);
    if (mainState.pid !== session.electronPid || !samePath(mainState.cwd, session.desktopRoot) || !samePath(mainState.executable, electron.executable)) throw Error('Connected main inspector is a different application session');
    const cdpPort = Number(mainState.cdpPort);
    if (!cdpPort) throw Error('Current app has no renderer CDP port; restart through start-dev.ps1 -DebugDesktop when authorized');
    assertListener(await nativeHelper('inspect', { pids: [], ports: [cdpPort] }), cdpPort, session.electronPid);
    const { chromium } = require('playwright');
    browser = await chromium.connectOverCDP(`http://127.0.0.1:${cdpPort}`);
    const pages = browser.contexts().flatMap((c) => c.pages()).filter((p) => { try { const u = new URL(p.url()); return u.origin === new URL(session.devServerUrl).origin && (!options.urlMarker || p.url().includes(options.urlMarker)) && (!options.sessionId || p.url().includes(`resumeSessionId=${encodeURIComponent(options.sessionId)}`)); } catch { return false; } });
    if (pages.length !== 1) throw Error(`Renderer selection is ambiguous (${pages.length} pages); pass --session-id or --url-marker`);
    page = pages[0];
    page.on('pageerror', (e) => report.events.push({ at: new Date().toISOString(), source: 'renderer', type: 'pageerror', detail: redact(e.stack || e.message) }));
    page.on('console', (m) => { if (['error', 'warning'].includes(m.type())) report.events.push({ at: new Date().toISOString(), source: 'renderer', type: `console-${m.type()}`, detail: redact(m.text()) }); });
    const logFiles = new Set([path.join(REPO, '.local/data/logs/desktop.log'), path.join(REPO, '.local/data/logs/desktop.stderr.log')]);
    const hostErrorsSeen = new Set();
    let initialSample = !prior;
    const sample = async () => {
      const currentSession = readJson(path.join(REPO, '.local/data/logs/dev-session.json'));
      if (currentSession?.electronPid !== session.electronPid || currentSession?.supervisorPid !== session.supervisorPid || currentSession?.state !== 'running') throw Error('Supervised development session changed during operation');
      const renderer = await rendererSnapshot(page, options.sessionId);
      if (options.directory && renderer.workingDirectory && !samePath(renderer.workingDirectory, options.directory)) throw Error('Selected renderer is bound to a different conversation/project directory');
      const directory = options.directory ? path.resolve(options.directory) : renderer.workingDirectory;
      const native = readNative(directory);
      const pids = [session.electronPid, session.supervisorPid, ...(native.engine?.pid ? [native.engine.pid] : [])];
      const current = await nativeHelper('inspect', { pids, ports: [inspectorPort, cdpPort, rendererPort] });
      if (!identityMatches(electron, current.processes[String(session.electronPid)]) || !identityMatches(supervisor, current.processes[String(session.supervisorPid)])) throw Error('Development process incarnation changed during operation');
      assertListener(current, inspectorPort, session.electronPid); assertListener(current, cdpPort, session.electronPid); assertListener(current, rendererPort, session.supervisorPid);
      if (native.engine) {
        native.actualProcessIdentity = current.processes[String(native.engine.pid)];
        const registry = readJson(path.join(REPO, '.local/runtime/geometry-providers.json'), {});
        native.expectedExecutable = registry[native.engine.provider]?.command || (native.engine.provider === 'native' ? path.join(REPO, '.local/runtime/native/bin/PartiCraft.exe') : null);
        native.processVerified = identityMatches(native.engine.process_identity, native.actualProcessIdentity) && samePath(native.expectedExecutable, native.actualProcessIdentity?.executable);
        native.observedStatus = native.processVerified ? native.engine.status : native.actualProcessIdentity ? 'identity-mismatch' : 'stopped';
        native.activeContextMatches = !native.engine.active_directory || samePath(native.engine.active_directory, directory);
        const logRoot = native.runtimeBase || native.base;
        logFiles.add(path.join(logRoot, 'engine.log')); logFiles.add(path.join(logRoot, 'native-fault.log'));
        logFiles.add(path.join(logRoot, 'native-runtime.log'));
        for (const field of ['appearance_error', 'results_appearance_error', 'error']) {
          const detail = native.hostAck?.[field];
          if (detail) {
            const identity = JSON.stringify([native.hostAck.request_id, field, detail]);
            if (!hostErrorsSeen.has(identity)) {
              hostErrorsSeen.add(identity);
              report.events.push({ at: new Date().toISOString(), source: path.join(native.base, 'host-ack.json'), type: field, detail: redact(detail), note: 'First observed in this operation; receipt timestamp is authoritative when present' });
            }
          }
        }
        for (const [stateName, state] of [['workspace', native.workspace], ['result', native.result]]) {
          if (state?.error) {
            const identity = JSON.stringify([stateName, state.error, state.revision, state.request_id]);
            if (!hostErrorsSeen.has(identity)) {
              hostErrorsSeen.add(identity);
              report.events.push({ at: new Date().toISOString(), source: path.join(native.base, stateName === 'workspace' ? 'workspace-state.json' : 'result-state.json'), type: `${stateName}-error`, detail: redact(state.error), note: 'First observed in this operation; retained even when no console traceback was printed' });
            }
          }
        }
      }
      const observed = { at: new Date().toISOString(), directory, renderer, native, main: await main.evaluate(MAIN_SNAPSHOT) };
      report.observations.push(observed);
      for (const filename of logFiles) {
        // A native runtime created/discovered by this operation must not lose
        // its first errors by establishing a new end-of-file baseline.
        const priorCursor = operationLogCursor(baseline[filename], initialSample);
        const delta = logDelta(filename, priorCursor);
        if (delta.cursor) { baseline[filename] = delta.cursor; cursor.logs[filename] = delta.cursor; }
        if (delta.diagnostics.length || delta.reset || delta.omittedBytes || !report.logs.some((l) => l.source === filename)) report.logs.push(delta);
      }
      initialSample = false;
      save(); return observed;
    };
    report.before = await sample();
    if (options.command === 'action') {
      if (!options.allowBusy && report.before.renderer.state && (report.before.renderer.state.chatState !== 'idle' || report.before.renderer.state.activePrompt)) throw Error('Selected internal AI is busy; action was not run (explicit --allow-busy is available for authorized debugging)');
      const action = readJson(path.resolve(options.actionFile));
      if (!action || !['main', 'renderer', 'ipc'].includes(action.target)) throw Error('Action target must be main, renderer, or ipc');
      report.action = { target: action.target, api: action.api, file: path.resolve(options.actionFile), sha256: crypto.createHash('sha256').update(fs.readFileSync(options.actionFile)).digest('hex'), startedAt: new Date().toISOString(), timeoutMs: options.actionTimeoutMs };
      save();
      try {
        if (action.target === 'main') report.action.result = await actionDeadline(main.evaluate(action.expression, options.actionTimeoutMs + 1000), options.actionTimeoutMs);
        else if (action.target === 'renderer') report.action.result = await actionDeadline(page.evaluate(action.expression), options.actionTimeoutMs);
        else {
          if (typeof action.api !== 'string' || !/^[a-zA-Z][\w]*(\.[a-zA-Z][\w]*)*$/.test(action.api)) throw Error('IPC action needs an existing window.electron API path');
          report.action.result = await actionDeadline(page.evaluate(async ({ api, args }) => { const names = api.split('.'); let owner = window.electron; for (const name of names.slice(0, -1)) owner = owner?.[name]; const method = owner?.[names.at(-1)]; if (typeof method !== 'function') throw Error('Existing preload API not found'); return method.apply(owner, args || []); }, action), options.actionTimeoutMs);
        }
        report.action.outcome = 'completed';
      } catch (e) { report.action.error = e.message; report.action.outcome = e instanceof ActionOutcomeUnknown ? 'unknown' : 'failed'; }
      report.action.completedAt = new Date().toISOString();
    }
    const duration = options.command === 'snapshot' ? 0 : options.seconds * 1000, deadline = Date.now() + duration;
    while (Date.now() < deadline) { await delay(Math.min(options.interval, deadline - Date.now())); await sample(); }
    report.after = await sample();
    if (!options.noCapture) {
      const current = report.after;
      if (!current.native.processVerified || !current.native.activeContextMatches) report.captures.push({ ok: false, reason: 'Native process/context not verified; no restore or model changes were attempted' });
      else {
        try {
          report.captures.push({ ok: true, kind: 'verified-native-screen-pixels', ...(await nativeHelper('capture', { directory: current.directory, output: path.join(out, 'native.png'), focus: Boolean(options.focus), electronPid: session.electronPid, processIdentity: current.native.actualProcessIdentity })) });
        } catch (e) { report.captures.push(captureFailure(e)); }
      }
    }
    report.ok = !report.action?.error;
    report.progressed = JSON.stringify([report.before.native.task, report.before.native.document, report.before.native.workspace]) !== JSON.stringify([report.after.native.task, report.after.native.document, report.after.native.workspace]);
  } catch (e) { report.error = e.stack || e.message; }
  finally {
    if (browser) await browser.close().catch((e) => { report.disconnectError = e.message; });
    main?.close();
    report.completedAt = new Date().toISOString();
    cursor.session = sessionIdentity; cursor.operationId = operationId; cursor.at = report.completedAt;
    fs.writeFileSync(path.join(out, 'cursor.json'), JSON.stringify(cursor, null, 2)); save();
  }
  return { ok: report.ok, operationId, report: path.join(out, 'report.json'), cursor: path.join(out, 'cursor.json'), error: redact(report.action?.error || report.error?.split('\n')[0]), images: report.captures.filter((x) => x.ok).map((x) => x.image) };
}

module.exports = { redact, providerBase, readNative, nativeTaskDiagnostic, recentNativeFailures, identityMatches, assertListener, logDelta, operationLogCursor, actionDeadline, inspectorDiagnostic, nativeHelperFailure, captureFailure, parseArgs, diagnose };
if (require.main === module) Promise.resolve().then(() => diagnose(parseArgs(process.argv.slice(2)))).then((result) => { console.log(JSON.stringify(result)); if (!result.ok) process.exitCode = 1; }).catch((e) => { console.error(JSON.stringify({ ok: false, error: redact(e.message) })); process.exitCode = 1; });
