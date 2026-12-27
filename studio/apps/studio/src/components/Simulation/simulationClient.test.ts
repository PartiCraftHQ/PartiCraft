import { afterEach, expect, it, vi } from 'vitest';
import { simulationRequest, solverRequest } from './simulationClient';

afterEach(() => {
  vi.unstubAllGlobals();
});

it.each(['DEVICE_BUSY', 'RESULTS_NOT_READY', 'RESULT_NOT_READY', 'OTHER'])(
  'retains structured 409 %s errors',
  async (code) => {
    vi.stubGlobal(
      'fetch',
      vi.fn().mockResolvedValue({
        ok: false,
        status: 409,
        json: async () => ({ error: { code, message: 'detail' } }),
      })
    );
    await expect(solverRequest('GET', '/jobs/id')).rejects.toMatchObject({
      code,
      status: 409,
      message: code === 'DEVICE_BUSY' ? '设备忙，请稍后重试。' : 'detail',
    });
  }
);

it.each(['cancel_requested', 'cancelled', 'failed'])(
  'uses the actual job status %s in a 202',
  async (status) => {
    const job = {
      job_id: 'job-a',
      status,
      diagnostic_artifacts: [{ artifact_id: 'diagnostic' }],
      progress_diagnostics: { worker_state: 'unknown' },
      event_seq: 2,
    };
    vi.stubGlobal(
      'fetch',
      vi.fn().mockResolvedValue({ ok: true, status: 202, json: async () => job })
    );
    const result = await simulationRequest('/tools/cancel_job', { job_id: job.job_id });
    expect(result).toMatchObject({ ...job, progress: NaN });
  }
);

it('shares frame-0 particle radius baseline across scalar field switches on the same jobId and phase without re-fetching frame 0', async () => {
  const makeMpm1Frame = (fieldKey: string, scalarValue: number) => {
    const positions = new Float32Array([0, 0, 0, 1, 0, 0]);
    const ids = new Uint32Array([10, 20]);
    const fieldValues = new Float32Array([scalarValue, scalarValue * 2]);
    let header = JSON.stringify({
      version: 1,
      count: 2,
      total_points: 2,
      sampled: false,
      fields: [fieldKey],
    });
    while (new TextEncoder().encode(header).byteLength % 4 !== 0) {
      header += ' ';
    }
    const headerBytes = new TextEncoder().encode(header);
    const totalLen =
      8 + headerBytes.byteLength + positions.byteLength + ids.byteLength + fieldValues.byteLength;
    const buf = new ArrayBuffer(totalLen);
    const u8 = new Uint8Array(buf);
    const dv = new DataView(buf);
    dv.setUint32(0, 0x314d504d, true); // "MPM1"
    dv.setUint32(4, headerBytes.byteLength, true);
    u8.set(headerBytes, 8);
    let offset = 8 + headerBytes.byteLength;
    u8.set(new Uint8Array(positions.buffer), offset);
    offset += positions.byteLength;
    u8.set(new Uint8Array(ids.buffer), offset);
    offset += ids.byteLength;
    u8.set(new Uint8Array(fieldValues.buffer), offset);
    return buf;
  };

  const fetchedUrls: string[] = [];
  vi.stubGlobal(
    'fetch',
    vi.fn(async (input: RequestInfo | URL) => {
      const url = String(input);
      fetchedUrls.push(url);
      const parsed = new URL(url, 'http://127.0.0.1');
      const field = parsed.searchParams.get('field') ?? 'pressure';
      return {
        ok: true,
        status: 200,
        headers: new Headers({ 'content-type': 'application/octet-stream' }),
        arrayBuffer: async () => makeMpm1Frame(field, field === 'pressure' ? 100 : 2.5),
      };
    })
  );

  // First scalar field request at frame 5 -> fetches frame 5 + frame 0 baseline once
  await simulationRequest('/tools/get_particle_frame', {
    job_id: 'job-field-cache-1',
    phase: 'solid',
    frame_index: 5,
    field: 'pressure',
  });
  const frame0CallsAfterFirstField = fetchedUrls.filter((u) => u.includes('/frames/0?')).length;
  expect(frame0CallsAfterFirstField).toBe(1);

  // Switch scalar field to velocity__magnitude at frame 5 -> must NOT fetch frame 0 again!
  await simulationRequest('/tools/get_particle_frame', {
    job_id: 'job-field-cache-1',
    phase: 'solid',
    frame_index: 5,
    field: 'velocity__magnitude',
  });
  const frame0CallsAfterFieldSwitch = fetchedUrls.filter((u) => u.includes('/frames/0?')).length;
  expect(frame0CallsAfterFieldSwitch).toBe(1);
});
