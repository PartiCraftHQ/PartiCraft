// Run from apps/studio. Optional argument points at the host's packages/cad-runtime.
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const ts = require('typescript');
const { execFileSync } = require('node:child_process');
const runtime = path.resolve(process.argv[2] || '../../packages/cad-runtime');
function load(source) {
  const exports = {};
  const code = fs.readFileSync(path.join(__dirname, '../src', source), 'utf8');
  const { outputText } = ts.transpileModule(code, {
    compilerOptions: { target: ts.ScriptTarget.ES2022, module: ts.ModuleKind.CommonJS },
  });
  new Function('exports', outputText)(exports);
  return exports;
}
const { FramePacket } = load('main/framePacket.ts');
const { hydrateBinaryViews } = load('geometry/frameViews.ts');
const protocol = execFileSync(
  process.env.PYTHON || 'python',
  [
    '-I',
    '-B',
    '-X',
    'utf8',
    '-c',
    `
from pathlib import Path
import io, json, sys, tempfile
runtime = Path(sys.argv[1])
sys.path[:0] = [str(runtime/'src'), str(runtime/'tests')]
from test_hub024_frame_budget import frame
from particraft_cad.__main__ import _run_worker, result_frame_binary
import numpy as np
with tempfile.TemporaryDirectory() as root:
    workspace = Path(root)
    source = frame(workspace)
    npz = next(workspace.rglob('solid.npz'))
    with np.load(npz) as data:
        arrays = dict(data)
    np.savez_compressed(npz, **arrays, particle_id=np.arange(256, dtype=np.uint32)+4000000000)
    base = dict(action='get_result_frame', binary=True, source_path=source)
    reply, _ = result_frame_binary(workspace, base)
    fields = reply['result']['result_frame']['phases']['solid']['fields']
    requests = [base, dict(base, max_packet_bytes=16384)]
    requests.extend(dict(base, max_packet_bytes=16384, phase_fields={'solid':f['key']}) for f in fields)
    sys.stdin = io.TextIOWrapper(io.BytesIO(b''.join((json.dumps(req)+'\\n').encode() for req in requests)))
    _run_worker(root)
`,
    runtime,
  ],
  {
    timeout: 30000,
    maxBuffer: 2 * 1024 * 1024,
    env: { ...process.env, CUDA_VISIBLE_DEVICES: '-1' },
  }
);
let cursor = 0;
function read(limit) {
  const end = cursor + 12 + protocol.readUInt32LE(cursor + 4) + protocol.readUInt32LE(cursor + 8);
  assert.ok(end <= protocol.length);
  const packet = new FramePacket(limit);
  let reply;
  while (cursor < end) {
    const next = Math.min(end, cursor + 257);
    reply = packet.push(protocol.subarray(cursor, next));
    cursor = next;
  }
  return hydrateBinaryViews(structuredClone(reply));
}
const full = read(65536).result.result_frame.phases.solid;
assert.equal(full.fields.length, 33);
assert.equal(full.particle_ids[255], 4000000255);
assert.equal(read(16384).error.code, 'result_too_large');
for (const { key } of full.fields) {
  const phase = read(16384).result.result_frame.phases.solid;
  assert.deepEqual(phase.fields, full.fields);
  assert.deepEqual(phase.particle_ids, full.particle_ids);
  assert.deepEqual(phase.positions, full.positions);
  assert.deepEqual(Object.keys(phase.scalars), [key]);
  assert.deepEqual(phase.scalars[key], full.scalars[key]);
  assert.deepEqual(phase.ranges[key], full.ranges[key]);
}
assert.equal(cursor, protocol.length);
console.log('PASS 35 MPB1 replies, 33 projected solid fields, uint32 IDs, 16 KiB rejection');
