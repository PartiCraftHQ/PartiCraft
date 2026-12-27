import { afterEach, beforeEach, expect, it, vi } from 'vitest';
import { decodePointCloud } from '../components/Simulation/pointCloud';
import { JobService } from './jobService';

vi.mock('electron', () => ({ shell: {} }));

// Presentation transport fixture only; no solver, result substitution or network.
function packet(fields: string[]) {
  const header = {
    version: 1,
    count: 2,
    total_points: 2,
    fields,
    field_ranges: Object.fromEntries(fields.map((field, index) => [field, [index, index + 1]])),
    bounding_box: [
      [0, 0, 0],
      [1, 1, 1],
    ],
    frame_index: 45,
    time: 0.2,
  };
  const json = new TextEncoder().encode(JSON.stringify(header));
  const size = Math.ceil(json.length / 4) * 4;
  const buffer = new ArrayBuffer(8 + size + 2 * (16 + 4 * fields.length));
  const view = new DataView(buffer);
  view.setUint32(0, 0x314d504d, true);
  view.setUint32(4, size, true);
  new Uint8Array(buffer, 8, size).fill(32);
  new Uint8Array(buffer, 8, json.length).set(json);
  new Float32Array(buffer, 8 + size, 6).set([0, 0, 0, 1, 1, 1]);
  new Uint32Array(buffer, 8 + size + 24, 2).set([0, 1]);
  fields.forEach((_field, index) =>
    new Float32Array(buffer, 8 + size + 32 + index * 8, 2).set([index, index + 1])
  );
  return buffer;
}

beforeEach(() => {
  vi.stubEnv('SOLVER_API_URL', 'http://fixture.invalid');
  vi.stubEnv('SOLVER_API_KEY', 'fixture-isolated-key');
});

afterEach(() => {
  vi.unstubAllGlobals();
  vi.unstubAllEnvs();
});

it('rechecks authoritative terminal status and conversation before claiming a follow-up', async () => {
  const intent = {
    id: 'intent-one',
    backend: 'mpm',
    job_id: 'job-abcd',
    projectId: 'project-one',
    sessionId: 'session-one',
    validation_id: 'validation-frozen',
    state: 'waiting',
  } as import('./types').JobContinuation;
  const repository = {
    resolve: () => ({ project: { id: 'project-one', name: 'QA' }, sessionId: 'session-one' }),
  };
  const service = new JobService(() => repository as never);
  vi.spyOn(service.continuations, 'list').mockReturnValue([intent]);
  vi.spyOn(service.continuations, 'observe').mockImplementation((value, job) => ({
    ...value,
    event: {
      id: 'terminal',
      status: job.status,
      validation_id: value.validation_id,
      observed_at: 'now',
    },
  }));
  const transition = vi
    .spyOn(service.continuations, 'transition')
    .mockReturnValue({ claimed: true, continuation: intent });
  let status = 'running';
  vi.stubGlobal(
    'fetch',
    vi.fn(async () => ({
      ok: true,
      json: async () => ({
        backend: 'mpm',
        job_id: 'job-abcd',
        workspace_path: '/qa',
        status,
        results_available: true,
      }),
    }))
  );
  const payload = {
    continuation: { id: intent.id, state: 'running', event: { status: 'succeeded' } },
  };
  expect(await service.action(intent, 'metadata', payload)).toMatchObject({ claimed: false });
  expect(transition).not.toHaveBeenCalled();
  status = 'failed';
  await service.action(intent, 'metadata', payload);
  expect(transition).toHaveBeenCalledWith(
    intent,
    intent.id,
    'running',
    expect.objectContaining({ status: 'failed', validation_id: 'validation-frozen' }),
    undefined
  );
});

it('forwards a selected field with its immutable result revision and leaves the frame uncapped', async () => {
  const request = vi.fn(async (_url: string) => ({
    ok: true,
    arrayBuffer: async () => packet(['solid.stress__component_2']),
  }));
  vi.stubGlobal('fetch', request);
  const service = new JobService(() => ({}) as never);
  await service.frame({ backend: 'mpm', job_id: 'job-aaaa' }, 4, 'solid', {
    field: 'solid.stress__component_2',
    revision: 'a'.repeat(64),
  });
  const url = new URL(request.mock.calls[0][0] as unknown as string);
  expect(url.searchParams.get('field')).toBe('solid.stress__component_2');
  expect(url.searchParams.get('revision')).toBe('a'.repeat(64));
  expect(url.searchParams.has('max_points')).toBe(false);
});

it('keeps healthy backend jobs when another service is unavailable', async () => {
  vi.stubGlobal(
    'fetch',
    vi.fn(async (url: string) =>
      url.includes('/compute/v1')
        ? {
            ok: false,
            status: 404,
            json: async () => ({
              code: 'SERVICE_ROUTE_MISSING',
              message: 'External service unavailable',
            }),
          }
        : {
            ok: true,
            json: async () => ({
              jobs: [{ job_id: 'job-aaaa', status: 'running' }],
              total: 1,
              active_count: 1,
            }),
          }
    )
  );
  const service = new JobService(() => ({ resolve: () => null }) as never);
  const page = await service.list();
  expect(page.jobs).toHaveLength(1);
  expect(page.complete).toBe(false);
  expect(page.active_count).toBe(1);
  expect(page.errors?.[0]).toContain('SERVICE_ROUTE_MISSING');
});

it.each([
  ['public', Array.from({ length: 27 }, (_, index) => `solid.scalar_${index}`)],
  ['historical', ['pressure', 'velocity_magnitude']],
] as const)('keeps the %s MPM scalar manifest and binary frame intact', async (_kind, fields) => {
  const names = [...fields];
  const manifest = {
    phases: ['solid'],
    fields: names.map((key) => ({ key, label: key, unit: 'Pa' })),
    frames: [{ frame_id: '45', time: 0.2 }],
  };
  const binary = packet(names);
  const json = vi.fn(async () => manifest);
  const arrayBuffer = vi.fn(async () => binary);
  const fetch = vi.fn(async (_url: string) => ({ ok: true, json, arrayBuffer }));
  vi.stubGlobal('fetch', fetch);
  const service = new JobService(() => {
    throw new Error('Result transport must not read a project repository');
  });
  const job = { backend: 'mpm' as const, job_id: 'job-aaaaaaaa', workspace_id: 'ws-owned' };
  expect(await service.manifest(job, 'solid')).toEqual(manifest);
  const result = (await service.frame(job, 45, 'solid')) as ArrayBuffer;
  expect(fetch.mock.calls[1]?.[0]).toBe(
    'http://fixture.invalid/v1/jobs/job-aaaaaaaa/frames/45?phase=solid&format=binary'
  );
  expect(json).toHaveBeenCalledTimes(1);
  expect(arrayBuffer).toHaveBeenCalledTimes(1);
  const cloud = decodePointCloud(result);
  expect(Object.keys(cloud.fields)).toEqual(names);
  expect([...cloud.fields[names.at(-1)!]]).toEqual([names.length - 1, names.length]);
  expect(cloud.ranges[names.at(-1)!]).toEqual([names.length - 1, names.length]);
  expect(cloud.count).toBe(2);
  expect(cloud.frameIndex).toBe(45);
});

it('keeps compute frames on their JSON transport without MPM binary parameters', async () => {
  const frame = { frame_index: 3, points: [{ particle_id: 0, position: [0, 0, 0] }] };
  const json = vi.fn(async () => frame);
  const arrayBuffer = vi.fn();
  const fetch = vi.fn(async (_url: string) => ({ ok: true, json, arrayBuffer }));
  vi.stubGlobal('fetch', fetch);
  const service = new JobService(() => {
    throw new Error('Frame transport must not read a project repository');
  });
  expect(await service.frame({ backend: 'compute', job_id: 'run-bbbbbbbb' }, 3, 'solid')).toEqual(
    frame
  );
  expect(fetch.mock.calls[0]?.[0]).toBe(
    'http://fixture.invalid/compute/v1/jobs/run-bbbbbbbb/frames/3'
  );
  expect(json).toHaveBeenCalledTimes(1);
  expect(arrayBuffer).not.toHaveBeenCalled();
});

it('returns the retry job with its backend and project association for the drawer', async () => {
  const result = {
    job_id: 'job-bbbb',
    workspace_id: 'ws-owned',
    workspace_path: 'fixture/project/chat',
    title: '原作业（重试）',
  };
  const fetch = vi.fn(async () => ({ ok: true, json: async () => result }));
  vi.stubGlobal('fetch', fetch);
  const service = new JobService(
    () =>
      ({
        resolve: () => ({
          project: { id: 'project-fixture', name: '内部测试（可统一删除）' },
          sessionId: 'session-fixture',
        }),
      }) as never
  );
  const job = await service.action(
    { backend: 'mpm', job_id: 'job-aaaa', workspace_id: 'ws-owned' },
    'retry',
    { idempotency_key: 'new-nonce' }
  );
  expect(fetch).toHaveBeenCalledWith(
    'http://fixture.invalid/v1/jobs/job-aaaa/retry',
    expect.objectContaining({
      method: 'POST',
      headers: expect.objectContaining({ 'X-Workspace-Id': 'ws-owned' }),
      body: JSON.stringify({ idempotency_key: 'new-nonce' }),
    })
  );
  expect(job).toEqual({
    ...result,
    backend: 'mpm',
    projectId: 'project-fixture',
    projectName: '内部测试（可统一删除）',
    sessionId: 'session-fixture',
  });
});
