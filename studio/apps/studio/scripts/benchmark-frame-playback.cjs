const fs = require('node:fs'),
  path = require('node:path'),
  cp = require('node:child_process'),
  { EventEmitter } = require('node:events'),
  ts = require('typescript');
// Run from apps/studio with node --expose-gc scripts/benchmark-frame-playback.cjs old (or new).
// Only transpile local trusted production functions. Inject a synthetic pipe, a
// structured clone and a 32 ms canvas acknowledgement. Never spawn CAD or a solver.
// The baseline predates an importable reader so extract its closure in memory.
process.chdir(path.resolve(__dirname, '../src'));
if (!global.gc || !['old', 'new'].includes(process.argv[2]))
  throw Error('Expected --expose-gc and old or new');
const speed = Number(process.argv[3] ?? 1);
if (![1, 2].includes(speed)) throw Error('Expected speed 1 or 2');
const old = process.argv[2] === 'old',
  n = 65536,
  count = 49,
  scale = n / 1422813,
  MiB = 1048576,
  delay = (ms) => new Promise((r) => setTimeout(r, ms)),
  now = () => performance.now();
const prefix = cp.execSync('git rev-parse --show-prefix', { encoding: 'utf8' }).trim();
const read = (p) =>
  (old
    ? cp.execFileSync('git', ['cat-file', 'blob', 'de3a982:' + prefix + p], { encoding: 'utf8' })
    : fs.readFileSync(p, 'utf8')
  ).replaceAll('\r\n', '\n');
const cut = (s, a, b) => {
  let i = s.indexOf(a),
    j = s.indexOf(b, i + 1);
  if (i < 0 || j < 0) throw Error(a + ' -> ' + b);
  return s.slice(i, j);
};
const compile = (src, env = {}) => {
  const result = {};
  const js = ts.transpileModule(src, {
    compilerOptions: { target: ts.ScriptTarget.ES2022, module: ts.ModuleKind.CommonJS },
  }).outputText;
  new Function('exports', ...Object.keys(env), js)(result, ...Object.values(env));
  return result;
};
const main = read('main/precisionCad.ts'),
  preview = read('components/Simulation/IndependentResultPreview.tsx'),
  playback = read('components/Simulation/ResultPlayback.tsx');
const frames = Array.from({ length: count }, (_, i) => ({ path: 'f' + i, time: i / 8 })),
  schedule = compile(read('components/Simulation/resultTiming.ts')).previewFrameSchedule(
    frames,
    's',
    speed,
    count
  );
// Same ratio of packet to budget as 1,422,813 particles. Exactly 49 frames.
let requested = 0,
  packets = 0,
  maxPacket = 0,
  peak = 0,
  wire = 0,
  latencies = [],
  clock = { current: null };
// MiB: RSS, V8 heap used, ArrayBuffer storage. Peak sampled on packet, clone and presentation.
const mem = () => {
  let { rss, heapUsed, arrayBuffers, external } = process.memoryUsage();
  peak = Math.max(peak, rss);
  return [rss, heapUsed, arrayBuffers, external].map((x) => +(x / MiB).toFixed(2));
};
const produce = (req) => {
  const k = req.phase_fields ? 1 : 11,
    size = (4 + k) * n * 4;
  const fields = Array.from({ length: 11 }, (_, i) => ({ key: 's' + i, label: 'value' }));
  const phase = {
    phase: 'water',
    total_points: n,
    fields,
    ranges: { s0: [0, 48] },
    binary_views: {
      positions: [0, 3 * n],
      particle_ids: [12 * n, n],
      scalars: Object.fromEntries(
        fields.slice(0, k).map(({ key }, i) => [key, [n * (16 + 4 * i), n]])
      ),
    },
  };
  const meta = Buffer.from(
    JSON.stringify({
      ok: true,
      result: {
        result_frame: {
          source_path: req.source_path,
          fields: [],
          points: [],
          phases: { water: phase },
        },
      },
    })
  );
  const buf = Buffer.alloc(12 + meta.length + size);
  buf.write('MPB1');
  buf.writeUInt32LE(meta.length, 4);
  buf.writeUInt32LE(size, 8);
  meta.copy(buf, 12);
  buf.fill(1, 12 + meta.length);
  buf.writeFloatLE(+req.source_path.slice(1), 12 + meta.length + 16 * n);
  packets++;
  wire += size;
  maxPacket = Math.max(maxPacket, buf.length);
  return buf;
};
const spawn = () => {
  const c = Object.assign(new EventEmitter(), {
    exitCode: null,
    stdout: new EventEmitter(),
    stdin: new EventEmitter(),
    kill() {
      c.killed = true;
    },
  });
  c.stdin.end = () => {};
  c.stdin.write = (line) =>
    setImmediate(() => {
      if (c.killed) return;
      const buf = produce(JSON.parse(line));
      for (let i = 0; i < buf.length; i += 65536) c.stdout.emit('data', buf.subarray(i, i + 65536));
      mem();
    });
  return c;
};
const frameViews = old ? {} : compile(read('geometry/frameViews.ts'));
const { FramePacket } = old ? {} : compile(read('main/framePacket.ts'));
const host = compile(
  cut(main, 'const MAX_CAD_REPLY_BYTES', 'function available()').replace(
    'MAIN_FRAME_CACHE_MAX_BYTES = 256',
    'MAIN_FRAME_CACHE_MAX_BYTES = ' + 256 * scale
  ) +
    '\nexport {getResultFrameFast}; export const size=()=>' +
    (old ? 'mainFrameCacheBytes' : '0'),
  {
    spawn,
    path,
    stat: async () => ({ mtimeMs: 1, size: 100 }),
    runtimeRoot: '.',
    pythonPath: 'mock',
    ...(old ? {} : { ...frameViews, FramePacket }),
  }
);
const api = {
  request: async (d, s, r) => {
    const t = now();
    requested++;
    const reply = structuredClone(
      await (old
        ? host.getResultFrameFast(d, r.source_path)
        : host.getResultFrameFast(r.viewer, d, r))
    );
    mem();
    latencies.push(now() - t);
    return reply;
  },
  releaseFrames() {
    host.disposeWorkspaceResources('.');
  },
};
const { decode } = compile(
  cut(preview, 'function phaseResultToCloud', 'function buildPhaseFieldGroups') +
    '\nexport const decode=decodeImportedFrame',
  { cloudFromPoints: () => ({ fields: {} }) }
);
function open() {
  if (!old) {
    const { FrameReader } = compile(
      read('components/Simulation/frameReader.ts').replace(/^import .*$/gm, ''),
      frameViews
    );
    const reader = new FrameReader(api, '.', 's', decode, Math.floor(128 * MiB * scale)),
      fields = { solid: '', water: 's0', rigid: '' };
    return {
      load: (p) => reader.load(p, fields),
      warm: (i) => i < 48 && reader.load(frames[i + 1].path, fields, true).catch(() => {}),
      size: () => reader.retainedBytes,
      close: () => reader.clear(),
    };
  }
  const cache = { current: new Map() },
    inflight = { current: new Map() },
    cacheBytesRef = { current: 0 };
  return compile(
    cut(preview, 'const MAX_FRAME_CACHE_COUNT', 'function phaseResultToCloud').replace(
      'MAX_FRAME_CACHE_BYTES = 256',
      'MAX_FRAME_CACHE_BYTES = ' + 256 * scale
    ) +
      cut(preview, '  const loadFrameByPath =', '  const onRendered') +
      '\nexport const load=loadFrameByPath;export const warm=(index)=>{const direction=1,active=true;' +
      cut(preview, '        const frames = series?.frames', '      })\n      .catch') +
      '};export const size=()=>cacheBytesRef.current;export const close=()=>{cache.current.clear();cacheBytesRef.current=0;inflight.current.clear()}',
    {
      directory: '.',
      sessionId: 's',
      useCallback: (f) => f,
      window: { electron: { precisionCad: api } },
      series: { frames },
      cache,
      cacheBytesRef,
      inflight,
      decodeImportedFrame: decode,
    }
  );
}
const tick = compile(
  'export function tick(index,ready,onChange){const playing=true,busy=false,count=49,loop=false,pendingRestartRef={current:false};' +
    cut(playback, '    if (index < count - 1) pendingRestartRef', '  }, [playing, ready') +
    '}',
  {
    clock,
    speed,
    window: { setTimeout },
    canonicalSchedule: schedule,
    DEFAULT_FALLBACK_FRAME_INTERVAL_MS: 180,
  }
).tick;
const stats = (a) => {
  let v = [...a].sort((a, b) => a - b);
  return [0.5, 0.95, 1].map((x) => +v[Math.ceil(x * v.length) - 1].toFixed(2));
};
(async () => {
  let view = open();
  for (let run = 1; run <= 2; run++) {
    requested = packets = wire = 0;
    latencies = [];
    let stamps = [],
      ms = [],
      maxCache = 0;
    for (let i = 0; i < count; i++) {
      let t = now();
      if (i) tick(i, false, () => {});
      const f = await view.load(frames[i].path);
      if (f.phases.water.cloud.fields.s0[0] !== i) throw Error('wrong frame');
      ms.push(now() - t);
      view.warm(i);
      await delay(32);
      stamps.push(now());
      maxCache = Math.max(maxCache, view.size());
      mem();
      if (i < 48)
        await new Promise((resolve) =>
          tick(i, true, (j) => {
            if (j !== i + 1) throw Error('order');
            resolve();
          })
        );
    }
    global.gc();
    console.log(
      JSON.stringify({
        old,
        run,
        speed,
        n,
        planned: schedule.slice(0, -1).reduce((s, x) => s + x.delayMs, 0),
        span: Math.round(stamps.at(-1) - stamps[0]),
        first: ms[0],
        frame: stats(ms),
        ipc: stats(latencies),
        gap: stats(stamps.slice(1).map((s, i) => s - stamps[i])),
        packets,
        requested,
        wire,
        maxPacket,
        cache: [host.size(), maxCache],
        mem: mem(),
        peak: peak / MiB,
      })
    );
  }
  view.close();
  for (let i = 1; i <= 20; i++) {
    await view.load('f0');
    view.warm(0);
    await delay(120);
    view.close();
    await delay(10);
    if ([5, 10, 20].includes(i)) {
      global.gc();
      console.log({ old, i, mem: mem(), host: host.size(), renderer: view.size() });
    }
  }
})().catch((e) => {
  console.error(e);
  process.exitCode = 1;
});
