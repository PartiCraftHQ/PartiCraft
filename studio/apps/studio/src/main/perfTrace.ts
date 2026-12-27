import { randomUUID } from 'node:crypto';

export function perfTrace(cold: boolean) {
  if (process.env.PARTICRAFT_PERF_TRACE !== '1') return;
  const start = performance.now();
  const trace_id = randomUUID();
  return (bytes: number) =>
    console.info(
      JSON.stringify({
        record_type: 'desktop_trace',
        trace_id,
        category: 'cad_open',
        cold_or_warm: cold ? 'cold' : 'warm',
        payload_bytes: bytes,
        worker_roundtrip_ms: performance.now() - start,
        main_rss_mb: process.memoryUsage().rss / 1048576,
      })
    );
}
