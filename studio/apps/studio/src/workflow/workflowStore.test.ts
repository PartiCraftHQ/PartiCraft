import { seriesBinding } from '../main/resultBinding';
import fs from 'node:fs';
import path from 'node:path';
import os from 'node:os';
import { createHash } from 'node:crypto';
import { afterEach, describe, expect, it } from 'vitest';
import { ProjectRepository } from '../projects/projectRepository';
import { WorkflowStore } from './workflowStore';

const roots: string[] = [];
const options = [
  { label: '继续', description: '使用当前模型', action: 'continue' as const },
  { label: '修改', description: '重新检查', action: 'revise' as const },
];
function setup() {
  const root = fs.mkdtempSync(path.join(os.tmpdir(), 'mpm-workflow-'));
  roots.push(root);
  const repo = new ProjectRepository(path.join(root, 'registry.json'));
  const workspace = repo.prepare(path.join(root, 'project'));
  repo.bind(workspace.path, 's');
  const statefile = path.join(workspace.path, '.solver-api/workspace.json');
  fs.mkdirSync(path.dirname(statefile));
  const model = (id: string) =>
    fs.writeFileSync(statefile, JSON.stringify({ geometry_id: id, validation_id: 'v-' + id }));
  model('g1');
  return { store: new WorkflowStore(() => repo), dir: workspace.path, repo, model };
}

it('records parameter-only geometry consent without publishing a displayed revision', () => {
  const { store, dir } = setup();
  const pending = store.request(
    dir,
    'geometry',
    'g1',
    '参数核对',
    '100 × 50 × 20 mm',
    options,
    true
  ).pending!;
  const message = store.answer(dir, pending.id, 0, '', true);
  const result = store.read(dir);
  expect(result.approvals.geometry).toBe('g1');
  expect(result.history.at(-1)).toMatchObject({ accepted: true, reviewBasis: 'parameters' });
  expect(result.displayedRevision).toBeNull();
  expect(message).toContain('尚未核验三维呈现');
});

it('preserves the original human request separately from the actual selected plan', () => {
  const { store, dir } = setup();
  const userRequest = {
    message_id: 'human-grid-request',
    text: '先给我5毫米网格方案，等确认后再生成，不提交计算。',
    context_sha256: 'a'.repeat(64),
  };
  const original = { ...userRequest };
  const pending = store.request(
    dir,
    'discretization',
    'grid-plan',
    '网格方案',
    '贴合包围盒',
    options,
    true,
    userRequest
  ).pending!;
  userRequest.text = 'outside mutation is not original user evidence';
  expect(store.read(dir).pending?.userRequest).toEqual(original);
  const continuation = store.answer(dir, pending.id, 0, '');
  const recorded = store.read(dir).history.at(-1)!;
  expect(recorded.userRequest).toEqual(original);
  expect(recorded).toMatchObject({ id: pending.id, answer: '继续', accepted: true });
  expect(continuation).toBe('网格方案：继续。请继续下一步。');
  expect(recorded.userRequest?.text).not.toBe(continuation);
  expect(store.read(dir).approvals.physics).toBeUndefined();
});

it('rejects malformed question provenance without creating a confirmation card', () => {
  const { store, dir } = setup();
  expect(() =>
    store.request(dir, 'review', 'plan', '方案', '描述', options, true, {
      message_id: 'human',
      text: '原问',
      context_sha256: 'not-a-context-digest',
    })
  ).toThrow('用户消息依据无效');
  expect(store.read(dir).pending).toBeNull();
});

it('invalidates an old decision before editing without consuming new surface references', () => {
  const { store, dir } = setup();
  store.reference(dir, { geometryId: 'g1', regionId: 'face-before', label: '上轮引用' });
  const previous = store.beginTurn(dir);
  store.reference(dir, { geometryId: 'g1', regionId: 'face-next', label: '本轮待引用' });
  const pending = store.request(dir, 'review', 'old-plan', '旧问题', '', options, true).pending!;
  const invalidated = store.invalidateIntent(dir);
  expect(invalidated.intentRevision).toBe(previous.intentRevision! + 1);
  expect(invalidated.pending).toBeNull();
  expect(invalidated.history.at(-1)).toMatchObject({ id: pending.id, accepted: false });
  expect(invalidated.references.map((item) => item.regionId)).toEqual(['face-next']);
  expect(invalidated.activeReferences.map((item) => item.regionId)).toEqual(['face-before']);
  const stale = store.request(
    dir,
    'review',
    'old-plan',
    '旧问题',
    '',
    options,
    true,
    undefined,
    previous.intentRevision
  );
  expect(stale.pending).toBeNull();
  const actualTurn = store.beginTurn(dir);
  expect(actualTurn.references).toEqual([]);
  expect(actualTurn.activeReferences.map((item) => item.regionId)).toEqual(['face-next']);
});

it('rejects parameter-only consent for revisions and other confirmation stages', () => {
  const { store, dir } = setup();
  const pending = store.request(dir, 'physics', 'v-g1', '工况', '工况参数', options, true).pending!;
  expect(() => store.answer(dir, pending.id, 0, '', true)).toThrow('几何确认');
  expect(store.read(dir).pending?.id).toBe(pending.id);
});

function readonlyResult(dir: string) {
  const jobId = 'job-authenticated-history';
  const folder = path.join(dir, '.particraft', 'result-sources');
  const key = createHash('sha256').update(jobId).digest('hex');
  const sourcePath = path.join(folder, `${key}.json`);
  const manifestPath = path.join(folder, `${key}.manifest.json`);
  const solver = { id: 'mpm.partitioned.solid-water', version: '2.0.0', build: 'original-build' };
  const profile = { id: 'mpm.explicit', version: '2.0.0', schema_sha256: 'a'.repeat(64) };
  const source = {
    schema: 'particraft-readonly-result-source/v1',
    read_only: true,
    job_id: jobId,
    job_status: 'succeeded',
    workspace_id: 'original-workspace',
    manifest_revision: 'b'.repeat(64),
    input_digest: 'c'.repeat(64),
    geometry_association: 'unbound',
    manifest_path: manifestPath,
    solver,
    profile,
  };
  const manifest = {
    job_id: jobId,
    revision: source.manifest_revision,
    complete: true,
    provenance: { solver, profile, input_digest: source.input_digest },
  };
  const save = () => {
    fs.mkdirSync(folder, { recursive: true });
    fs.writeFileSync(sourcePath, JSON.stringify(source));
    fs.writeFileSync(manifestPath, JSON.stringify(manifest));
  };
  save();
  return { jobId, source, manifest, sourcePath, manifestPath, save };
}
afterEach(() => {
  for (const root of roots.splice(0)) fs.rmSync(root, { recursive: true, force: true });
});
describe('durable simulation decisions', () => {
  it('authorizes exact selected files regardless of format and retains them for the turn', () => {
    const { store, dir, repo } = setup();
    const external = path.join(path.dirname(dir), 'selected-attachments');
    fs.mkdirSync(external);
    const selected = ['terrain.npz', 'material.csv', 'notes.unknown'].map((name) =>
      path.join(external, name)
    );
    for (const filename of selected) fs.writeFileSync(filename, 'selected source');
    const neighbour = path.join(external, 'unselected.npz');
    fs.writeFileSync(neighbour, 'not selected');
    store.allowImports(dir, [
      ...selected,
      selected[0],
      external,
      path.join(external, 'missing.npz'),
      'relative.npz',
    ]);
    store.beginTurn(dir);
    const restored = new WorkflowStore(() => repo).read(dir);
    expect(restored.allowedImports).toEqual(selected.map((filename) => fs.realpathSync(filename)));
    expect(restored.allowedImports).not.toContain(fs.realpathSync(neighbour));
    for (const filename of selected)
      expect(fs.readFileSync(filename, 'utf8')).toBe('selected source');
  });
  it('defaults new workspaces to automatic and retains saved guided choices', () => {
    const { store, dir, repo } = setup();
    expect(store.read(dir).mode).toBe('automatic');
    store.setMode(dir, 'guided');
    expect(new WorkflowStore(() => repo).read(dir)).toMatchObject({
      mode: 'guided',
      modeExplicitlySet: true,
    });
  });
  it('pins only published samples at the exact selected path before the result pointer exists', () => {
    const { dir, store, repo } = setup();
    const job = 'job-native';
    const revision = 'a'.repeat(64);
    const folder = 'results/' + seriesBinding(job, revision).folder;
    const framePath = folder + '/frames/000000.json';
    const write = (file: string, data: unknown) => {
      fs.mkdirSync(path.dirname(path.join(dir, file)), { recursive: true });
      fs.writeFileSync(path.join(dir, file), JSON.stringify(data));
    };
    write('.solver-integration/state.json', { jobs: { [job]: {} } });
    const identity = { job_id: job, manifest_revision: revision, snapshot_index_version: 2 };
    write(folder + '/series.json', { ...identity, kind: 'unified-dual-phase',
      selected_frame_path: framePath, frames: [{ path: framePath }] });
    write(framePath, { ...identity, schema: 'particraft.unified-dual-phase-frame/1',
      phases: { water: 'water.npz' }, sample_ids: { water: 'first' }, phase_fields: { water: ['mass'] } });
    const field = { datasetId: 'water', phase: 'water', fieldId: 'mass', component: 'magnitude', sampleId: 'first' };
    const selection = { framePath, fields: [field] };
    const opened = store.showNativeResult(dir, job, revision, selection);
    expect(opened.nativeResultView).toEqual({ jobId: job, revision: opened.revision,
      manifestRevision: revision, fieldSelection: selection });
    for (const patch of [{ sampleId: 'other' }, { fieldId: 'pressure' }, { component: 1 },
      { datasetId: 'solid' }, { phase: 'rigid' }]) {
      expect(() => store.showNativeResult(dir, job, revision,
        { framePath, fields: [{ ...field, ...patch }] })).toThrow();
    }
    expect(() => store.showNativeResult(dir, job, 'b'.repeat(64), selection)).toThrow();
    expect(() => store.showNativeResult(dir, job, revision, { ...selection, framePath: '../' + framePath })).toThrow();
    expect(new WorkflowStore(() => repo).read(dir).nativeResultView).toEqual(opened.nativeResultView);
    expect(store.showNativeResult(dir, job, revision).nativeResultView).not.toHaveProperty('fieldSelection');
  });

  it('opens native results only for jobs registered to this conversation without claiming display', () => {
    const { store, dir, model } = setup();
    const filename = path.join(dir, '.solver-integration', 'state.json');
    fs.mkdirSync(path.dirname(filename));
    fs.writeFileSync(filename, JSON.stringify({ jobs: { 'job-new': { title: '真实水体计算' } } }));
    expect(() => store.showNativeResult(dir, 'job-foreign')).toThrow('当前对话');
    const before = store.read(dir);
    const opened = store.showNativeResult(dir, 'job-new');
    expect(opened.nativeResultView).toEqual({ jobId: 'job-new', revision: before.revision + 1 });
    expect(opened).not.toHaveProperty('nativeResultDisplayed');
    expect(opened.geometryId).toBe('g1');
    model('g2');
    expect(store.read(dir).nativeResultView).toEqual(opened.nativeResultView);
    const pinned = store.showNativeResult(dir, 'job-new', 'revision-two');
    expect(pinned.nativeResultView).toMatchObject({ jobId: 'job-new', manifestRevision: 'revision-two' });
    expect(pinned).not.toHaveProperty('nativeResultDisplayed');
  });

  it('opens an authenticated coherent read-only result in an empty chat without adopting jobs or CAD', () => {
    const { store, dir, repo } = setup();
    fs.unlinkSync(path.join(dir, '.solver-api', 'workspace.json'));
    const saved = readonlyResult(dir);
    const sourceBytes = fs.readFileSync(saved.sourcePath);
    const manifestBytes = fs.readFileSync(saved.manifestPath);
    const before = store.read(dir);
    const opened = store.showNativeResult(dir, saved.jobId);
    expect(opened.nativeResultView).toEqual({
      jobId: saved.jobId,
      revision: before.revision + 1,
      readOnly: true,
      manifestRevision: saved.manifest.revision,
    });
    expect(opened.geometryId).toBeNull();
    expect(opened.validationId).toBeNull();
    expect(opened.approvals).toEqual({});
    expect(fs.existsSync(path.join(dir, '.solver-integration', 'state.json'))).toBe(false);
    expect(fs.readFileSync(saved.sourcePath)).toEqual(sourceBytes);
    expect(fs.readFileSync(saved.manifestPath)).toEqual(manifestBytes);
    expect(new WorkflowStore(() => repo).read(dir).nativeResultView).toEqual(
      opened.nativeResultView
    );
    expect(() =>
      store.showResult(dir, {
        jobId: saved.jobId,
        backend: 'mpm',
        field: 'pressure',
        phase: 'solid',
        frame: 0,
      })
    ).toThrow('当前对话');
  });

  it.each([
    'missing-source',
    'read-only',
    'schema',
    'job',
    'status',
    'revision',
    'solver',
    'profile',
    'input-digest',
    'manifest-path',
    'complete',
  ])('does not open an incoherent or out-of-project read-only reference: %s', (change) => {
    const { store, dir } = setup();
    const saved = readonlyResult(dir);
    if (change === 'read-only') saved.source.read_only = false;
    if (change === 'schema') saved.source.schema = 'unverified';
    if (change === 'job') saved.source.job_id = 'another-job';
    if (change === 'status') saved.source.job_status = 'running';
    if (change === 'revision') saved.source.manifest_revision = 'd'.repeat(64);
    if (change === 'solver') saved.source.solver = { ...saved.source.solver, version: '2.1.0' };
    if (change === 'profile') saved.source.profile = { ...saved.source.profile, version: '2.1.0' };
    if (change === 'input-digest') saved.source.input_digest = 'e'.repeat(64);
    if (change === 'manifest-path')
      saved.source.manifest_path = path.join(dir, '..', 'another-chat', 'manifest.json');
    if (change === 'complete') saved.manifest.complete = false;
    saved.save();
    if (change === 'missing-source') fs.unlinkSync(saved.sourcePath);
    expect(() => store.showNativeResult(dir, saved.jobId)).toThrow('当前对话');
    expect(store.read(dir).nativeResultView).toBeUndefined();
    expect(fs.existsSync(path.join(dir, '.solver-integration', 'state.json'))).toBe(false);
  });

  it('binds result commands to the current job and rejects stale display receipts', () => {
    const { store, dir } = setup();
    const statefile = path.join(dir, '.solver-api/workspace.json');
    fs.writeFileSync(statefile, JSON.stringify({ geometry_id: 'g1', job_id: 'job-a' }));
    const command = {
      jobId: 'job-a',
      backend: 'mpm' as const,
      field: 'pressure',
      phase: 'all',
      frame: 2,
    };
    expect(() => store.showResult(dir, { ...command, jobId: 'other' })).toThrow('当前对话');
    expect(() => store.showResult(dir, { ...command, frame: -1 })).toThrow('无效');
    const first = store.showResult(dir, command).resultView!.revision;
    const second = store.showResult(dir, { ...command, field: 'velocity_magnitude' }).resultView!
      .revision;
    store.resultDisplayed(dir, first);
    expect(store.read(dir).resultViewReceipt).toBeNull();
    store.resultDisplayed(dir, second);
    expect(store.read(dir).resultViewReceipt).toEqual({ revision: second, status: 'displayed' });
  });
  it('queues an authorized result video export inside reports and records its receipt', () => {
    const { store, dir } = setup();
    const statefile = path.join(dir, '.solver-api/workspace.json');
    fs.writeFileSync(statefile, JSON.stringify({ geometry_id: 'g1', job_id: 'job-a' }));
    const command = store.exportResult(dir, {
      jobId: 'job-a',
      backend: 'mpm',
      phase: 'all',
      format: 'gif',
      speed: 3,
      resolution: '720',
      filename: '坝体结果',
    }).resultExport!;
    expect(command.outputPath).toBe(path.join(dir, 'reports', '坝体结果.gif'));
    expect(command.resolution).toBe('720');
    expect(() =>
      store.exportResult(dir, {
        jobId: 'job-a',
        backend: 'mpm',
        phase: 'all',
        format: 'gif',
        speed: 11,
      })
    ).toThrow('0.1 到 10');
    store.resultExported(dir, command.revision, command.outputPath);
    expect(store.read(dir).resultExportReceipt).toMatchObject({
      revision: command.revision,
      status: 'exported',
      path: 'reports/坝体结果.gif',
    });
  });
  it('defaults new conversations to MPM, restores selection, and cannot switch during a tool call', () => {
    const { store, dir, repo } = setup();
    expect(store.read(dir).solver?.id ?? 'mpm').toBe('mpm');
    const native = {
      id: 'abq-1',
      adapter: 'abaqus' as const,
      label: 'Abaqus',
      version: '2024',
      status: 'ready' as const,
    };
    const lease = store.acquire(dir, false);
    expect(() => store.setSolver(dir, native)).toThrow('操作完成');
    store.release(dir, lease);
    store.setSolver(dir, native);
    expect(new WorkflowStore(() => repo).read(dir).solver?.id).toBe(native.id);
    const another = repo.prepare(path.join(dir, '../../'));
    expect(store.read(another.path).solver?.id ?? 'mpm').toBe('mpm');
  });
  it('blocks work indefinitely until an explicit choice and restores after restart', () => {
    const { store, dir, repo } = setup();
    store.setMode(dir, 'guided');
    const request = store.request(dir, 'geometry', 'g1', '检查模型', '', options).pending!;
    expect(() => store.acquire(dir, false)).toThrow('等待');
    const restored = new WorkflowStore(() => repo);
    expect(restored.read(dir).pending?.id).toBe(request.id);
    restored.answer(dir, request.id, 0, '');
    expect(restored.read(dir).approvals.geometry).toBe('g1');
    expect(restored.acquire(dir, false)).toBeTruthy();
    expect(() => restored.answer(dir, request.id, 0, '')).toThrow('已更新');
  });
  it('mode change does not approve an outstanding decision', () => {
    const { store, dir } = setup();
    store.setMode(dir, 'guided');
    store.request(dir, 'geometry', 'g1', '检查模型', '', options);
    store.setMode(dir, 'automatic');
    expect(() => store.acquire(dir, false)).toThrow('等待');
  });
  it('custom edits invalidate confirmation rather than accepting the recommended option', () => {
    const { store, dir } = setup();
    store.setMode(dir, 'guided');
    const decision = store.request(dir, 'geometry', 'g1', '检查模型', '', options).pending!;
    store.answer(dir, decision.id, 0, '加高山体');
    expect(store.read(dir).approvals.geometry).toBeUndefined();
  });
  it('model revisions invalidate questions, references and earlier display acknowledgments', () => {
    const { store, dir, model } = setup();
    store.setMode(dir, 'guided');
    const decision = store.request(dir, 'geometry', 'g1', '检查模型', '', options).pending!;
    store.reference(dir, { geometryId: 'g1', regionId: 'r1', label: '坡面' });
    model('g2');
    expect(store.read(dir).references).toEqual([]);
    expect(() => store.answer(dir, decision.id, 0, '')).toThrow('已更新');
    expect(() => store.show(dir, 'g1', ['r1'], false)).toThrow('已经更新');
  });
  it('allows automatic checkpoints but honors explicit review', () => {
    const { store, dir } = setup();
    store.setMode(dir, 'automatic');
    expect(store.request(dir, 'geometry', 'g1', '检查模型', '', options).pending).toBeNull();
    expect(
      store.request(dir, 'review', 'g1', '先让我检查', '', options, true).pending
    ).not.toBeNull();
  });
  it('serializes mutations and clears abandoned leases after app restart', () => {
    const { store, dir, repo } = setup();
    const lease = store.acquire(dir, true);
    expect(() => store.acquire(dir, false)).toThrow('正在执行');
    expect(() => store.release(dir, 'wrong')).toThrow('失效');
    store.release(dir, lease);
    store.acquire(dir, true);
    expect(new WorkflowStore(() => repo).read(dir).editing).toBe(false);
  });
});
