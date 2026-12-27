// Summaries of actual exported messages only; never executes model/tool content.
const crypto = require('node:crypto');
const fs = require('node:fs');
const record = (value) => value !== null && typeof value === 'object' && !Array.isArray(value);
const digest = (value) => crypto.createHash('sha256').update(value).digest('hex');

function toolSummary(raw) {
  const wrapped = record(raw) && 'status' in raw;
  const call = wrapped ? raw.value : raw;
  if (!record(call) || typeof call.name !== 'string' || raw?.status === 'error') {
    return {
      id: raw?.requestId, name: null, malformedRequest: true,
      requestStatus: wrapped ? raw.status : 'unknown',
      ...(typeof raw?.error === 'string' ? { error: raw.error } : {}),
    };
  }
  const args = record(call.arguments) ? call.arguments : record(call.args) ? call.args : {};
  const source = args.source;
  return {
    id: raw?.requestId ?? call.id, name: call.name, argumentKeys: Object.keys(args),
    sourcePath: args.source_path,
    source: typeof source === 'string' ? {
      bytes: Buffer.byteLength(source), sha256: digest(source),
      bspline: /BSplineSurface|buildFromPolesMultsKnots|buildFromPoles/.test(source),
      meshToBrep: /makeShapeFromMesh|createShapeFromMesh/.test(source),
      cachedSurfaceMentioned: /surface\s*=.*\.Surface/.test(source), sourcePath: args.source_path,
    } : undefined,
  };
}

function responseSummary(raw) {
  const wrapped = record(raw) && 'status' in raw;
  const response = wrapped ? raw.value : raw;
  const payloads = [];
  if (record(response?.structuredContent)) payloads.push(response.structuredContent);
  for (const item of Array.isArray(response?.content) ? response.content : []) {
    if (item?.type === 'text') {
      try {
        const value = JSON.parse(item.text);
        if (record(value)) payloads.push(value);
      } catch { /* Plain diagnostic text is not a structured receipt. */ }
    }
  }
  return {
    id: raw?.requestId,
    jsonBytes: Buffer.byteLength(JSON.stringify(raw ?? null)),
    resultStatus: wrapped ? raw.status : record(response) ? 'unwrapped' : 'unknown',
    isError: raw?.status === 'error' || response?.isError === true,
    ...(typeof raw?.error === 'string' ? { error: raw.error } : {}),
    ...(!record(response) || !Array.isArray(response.content) ? { malformedResponse: true } : {}),
    receipts: payloads.map((payload) => ({
      ok: payload.ok, summary: payload.summary, error: payload.error,
      taskId: payload.task?.task_id || payload.task_id, status: payload.task?.status || payload.status,
      checkpointCount: Array.isArray(payload.task?.checkpoints) ? payload.task.checkpoints.length : undefined,
      checkpointDocumentsPresent: Array.isArray(payload.task?.checkpoints)
        ? payload.task.checkpoints.some((checkpoint) => record(checkpoint) && 'documents' in checkpoint)
        : undefined,
      fullTaskPath: payload.task?.full_task_path, stdoutTruncated: payload.task?.stdout_truncated,
      executionSourcePath: payload.task?.execution_source_path,
      executionSourceSha256: payload.task?.execution_source_sha256,
      timings: payload.task?.timings,
    })),
  };
}

function auditExecutionSource(task) {
  const sourcePath = task?.execution_source_path;
  const expectedSha256 = task?.execution_source_sha256;
  if (typeof sourcePath !== 'string' || typeof expectedSha256 !== 'string') {
    return { verified: false, reason: 'Frozen execution-source identity is unavailable.',
      originalSourcePath: task?.source_path };
  }
  try {
    const bytes = fs.readFileSync(sourcePath);
    const sha256 = digest(bytes);
    return { verified: sha256 === expectedSha256, executionSourcePath: sourcePath,
      expectedSha256, sha256, bytes: bytes.length, originalSourcePath: task.source_path };
  } catch (error) {
    return { verified: false, executionSourcePath: sourcePath, expectedSha256,
      error: error.message, originalSourcePath: task.source_path };
  }
}

module.exports = { toolSummary, responseSummary, auditExecutionSource };
