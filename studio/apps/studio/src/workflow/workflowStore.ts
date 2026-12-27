import { validateSelection } from '../main/resultBinding';
import fs from 'node:fs';
import path from 'node:path';
import { createHash, randomUUID } from 'node:crypto';
import { isDeepStrictEqual } from 'node:util';
import type { ProjectRepository } from '../projects/projectRepository';
import type {
  AutomationMode,
  Checkpoint,
  DecisionOption,
  DecisionRequestEvidence,
  GeometryReference,
  WorkflowState,
} from './types';

const stamp = () => new Date().toISOString();
const initial = (): WorkflowState => ({
  version: 1,
  revision: 0,
  mode: 'automatic',
  geometryId: null,
  validationId: null,
  particleSetId: null,
  approvals: {},
  pending: null,
  history: [],
  references: [],
  activeReferences: [],
  display: null,
  displayedRevision: null,
  editing: false,
  toolLease: null,
});

/** Studio owns decisions. Solver state is read-only here and remains owned by the public API. */
export class WorkflowStore {
  private leases = new Set<string>();
  constructor(private repository: () => ProjectRepository) {}

  private filename(directory: string) {
    const workspace = this.repository().resolve(directory);
    if (!workspace) throw new Error('请先在项目中建立对话');
    return path.join(workspace.path, '.mpm-studio', 'workflow.json');
  }
  private save(directory: string, state: WorkflowState) {
    const filename = this.filename(directory);
    state.revision += 1;
    fs.mkdirSync(path.dirname(filename), { recursive: true });
    const temporary = `${filename}.${randomUUID()}.tmp`;
    fs.writeFileSync(temporary, JSON.stringify(state, null, 2));
    fs.renameSync(temporary, filename);
    return state;
  }
  read(directory: string): WorkflowState {
    const filename = this.filename(directory);
    const state: WorkflowState = fs.existsSync(filename)
      ? JSON.parse(fs.readFileSync(filename, 'utf8'))
      : initial();
    const native = state.solver && state.solver.adapter !== 'mpm';
    const authorityFile = path.join(
      directory,
      native ? '.tianix-compute' : '.solver-api',
      'workspace.json'
    );
    const authority = fs.existsSync(authorityFile)
      ? JSON.parse(fs.readFileSync(authorityFile, 'utf8'))
      : {};
    const geometryId = typeof authority.geometry_id === 'string' ? authority.geometry_id : null;
    const validationId =
      typeof authority.validation_id === 'string' ? authority.validation_id : null;
    const particleSetId =
      typeof authority.particle_set_id === 'string' ? authority.particle_set_id : null;
    const particleSignature =
      typeof authority.particle_signature === 'string' ? authority.particle_signature : null;
    let changed = false;
    if (state.geometryId !== geometryId) {
      state.geometryId = geometryId;
      state.approvals = {};
      state.pending = null;
      state.display = geometryId
        ? { geometryId, regionIds: [], particles: false, revision: state.revision + 1 }
        : null;
      state.displayedRevision = null;
      state.references = [];
      state.activeReferences = [];
      changed = true;
    }
    if (state.validationId !== validationId) {
      state.validationId = validationId;
      delete state.approvals.physics;
      delete state.approvals.discretization;
      if (state.pending?.stage === 'physics') state.pending = null;
      changed = true;
    }
    if (state.particleSetId !== particleSetId) {
      state.particleSetId = particleSetId;
      changed = true;
    }
    if ((state.particleSignature ?? null) !== particleSignature) {
      state.particleSignature = particleSignature;
      delete state.approvals.particles;
      if (state.pending?.stage === 'particles') state.pending = null;
      changed = true;
    }
    if (state.toolLease && !this.leases.has(state.toolLease)) {
      state.toolLease = null;
      state.editing = false;
      changed = true;
    }
    return changed ? this.save(directory, state) : state;
  }
  setMode(directory: string, mode: AutomationMode) {
    if (!['automatic', 'guided'].includes(mode)) throw new Error('无效的自动化模式');
    const state = this.read(directory);
    state.mode = mode;
    state.modeExplicitlySet = true;
    // Changing modes never resolves a decision the user has already been shown.
    return this.save(directory, state);
  }
  private supersedeIntent(state: WorkflowState) {
    // Steering is accepted immediately; an already running atomic operation
    // finishes at its safe boundary and may not publish a stale decision.
    state.intentRevision = (state.intentRevision ?? 0) + 1;
    if (state.pending) {
      state.history.push({
        ...state.pending,
        answer: '用户提出新的要求',
        accepted: false,
        answeredAt: stamp(),
      });
      state.pending = null;
    }
  }
  invalidateIntent(directory: string) {
    const state = this.read(directory);
    this.supersedeIntent(state);
    // Editing invalidates old decisions before the Agent history is truncated.
    // The eventual normal turn, not this invalidation, consumes new references.
    return this.save(directory, state);
  }
  beginTurn(directory: string) {
    const state = this.read(directory);
    this.supersedeIntent(state);
    state.activeReferences = state.references;
    state.references = [];
    return this.save(directory, state);
  }
  allowImports(directory: string, filenames: string[]) {
    const state = this.read(directory);
    const allowed = filenames
      .filter(
        (filename) =>
          path.isAbsolute(filename) && fs.statSync(filename, { throwIfNoEntry: false })?.isFile()
      )
      .map((filename) => fs.realpathSync(filename));
    state.allowedImports = [...new Set([...(state.allowedImports ?? []), ...allowed])];
    return this.save(directory, state);
  }
  request(
    directory: string,
    stage: Checkpoint,
    subject: string,
    title: string,
    description: string,
    options: DecisionOption[],
    force = false,
    userRequest?: DecisionRequestEvidence | null,
    expectedIntentRevision?: number
  ) {
    const state = this.read(directory);
    // No await separates this comparison from saving the pending decision.
    // A new/edited user turn advances the revision in this same host process.
    if (
      expectedIntentRevision !== undefined &&
      (state.intentRevision ?? 0) !== expectedIntentRevision
    )
      return state;
    if (state.pending) return state;
    if (
      !subject ||
      !['geometry', 'particles', 'discretization', 'physics', 'review'].includes(stage)
    )
      throw new Error('确认对象无效');
    if (!force && (state.mode === 'automatic' || state.approvals[stage] === subject)) return state;
    if (
      options.length < 2 ||
      options.length > 3 ||
      options.some((o) => !o.label || !['continue', 'revise'].includes(o.action))
    ) {
      throw new Error('请提供两到三个有效选项');
    }
    if (
      userRequest != null &&
      (typeof userRequest.message_id !== 'string' ||
        !userRequest.message_id ||
        typeof userRequest.text !== 'string' ||
        !userRequest.text.trim() ||
        typeof userRequest.context_sha256 !== 'string' ||
        !/^[a-f0-9]{64}$/.test(userRequest.context_sha256))
    )
      throw new Error('确认问题的用户消息依据无效');
    state.pending = {
      id: randomUUID(),
      stage,
      subject,
      title,
      description,
      options,
      createdAt: stamp(),
      ...(userRequest ? { userRequest: { ...userRequest } } : {}),
    };
    return this.save(directory, state);
  }
  answer(
    directory: string,
    decisionId: string,
    option: number | null,
    custom: string,
    parameterOnly = false
  ) {
    const state = this.read(directory);
    const pending = state.pending;
    if (!pending || pending.id !== decisionId) throw new Error('该问题已更新，请使用当前选择卡片');
    const choice = option === null ? undefined : pending.options[option];
    if (!custom.trim() && !choice) throw new Error('请选择一个选项或填写自定义要求');
    const answer = custom.trim() || choice!.label;
    const accepted = !custom.trim() && choice?.action === 'continue';
    if (parameterOnly && (pending.stage !== 'geometry' || !accepted))
      throw new Error('仅按参数表继续需要明确选择几何确认选项');
    if (accepted) state.approvals[pending.stage] = pending.subject;
    else {
      delete state.approvals[pending.stage];
      if (pending.stage === 'geometry') delete state.approvals.particles;
      if (pending.stage !== 'review') delete state.approvals.physics;
    }
    state.history.push({
      ...pending,
      answer,
      accepted,
      answeredAt: stamp(),
      ...(parameterOnly ? { reviewBasis: 'parameters' as const } : {}),
    });
    state.pending = null;
    this.save(directory, state);
    return `${pending.title}：${answer}${parameterOnly ? '。用户明确选择不看三维视图，按参数表继续；尚未核验三维呈现，请保留参数表核对' : ''}${accepted ? '。请继续下一步。' : '。请按此要求修改，更新右侧后再让我确认。'}`;
  }
  acquire(directory: string, editing: boolean) {
    const state = this.read(directory);
    if (state.pending) throw new Error('正在等待用户选择，不能继续执行');
    if (state.toolLease) throw new Error('当前对话已有操作正在执行');
    const lease = randomUUID();
    this.leases.add(lease);
    state.toolLease = lease;
    state.editing = editing;
    state.lastToolError = undefined;
    this.save(directory, state);
    return lease;
  }
  release(directory: string, lease: string, error?: string) {
    const state = this.read(directory);
    if (state.toolLease !== lease) throw new Error('操作状态已失效');
    this.leases.delete(lease);
    state.toolLease = null;
    state.editing = false;
    state.lastToolError = error;
    return this.save(directory, state);
  }
  show(directory: string, geometryId: string, regionIds: string[], particles: boolean) {
    const state = this.read(directory);
    if (!geometryId || geometryId !== state.geometryId) throw new Error('模型已经更新，请重新选择');
    state.display = { geometryId, regionIds, particles, revision: state.revision + 1 };
    state.displayedRevision = null;
    return this.save(directory, state);
  }
  displayed(directory: string, revision: number) {
    const state = this.read(directory);
    if (
      state.display?.revision === revision &&
      !state.editing &&
      state.displayedRevision !== revision
    ) {
      state.displayedRevision = revision;
      this.save(directory, state);
    }
  }
  setSolver(directory: string, solver: import('../compute/types').SolverInstallation) {
    const state = this.read(directory);
    if (state.toolLease) throw new Error('当前操作完成后才能切换求解器');
    if ((state.solver?.id ?? 'mpm') === solver.id) return state;
    state.solver = solver;
    state.approvals = {};
    state.pending = null;
    state.resultView = null;
    state.resultViewReceipt = null;
    return this.save(directory, state);
  }
  showNativeResult(directory: string, jobId: string, manifestRevision?: string, rawSelection?: unknown) {
    const state = this.read(directory);
    if (typeof jobId !== 'string' || !jobId.trim())
      throw new Error('当前对话没有有效的结果任务引用');
    const filename = path.join(directory, '.solver-integration', 'state.json');
    const receipt = fs.existsSync(filename) ? JSON.parse(fs.readFileSync(filename, 'utf8')) : {};
    if (!receipt.jobs || !Object.prototype.hasOwnProperty.call(receipt.jobs, jobId)) {
      // The public SDK persists authenticated historical references separately
      // from owned jobs. This only opens the normal native panel; it grants no
      // submit/cancel authority or association with the current CAD document.
      const folder = path.join(directory, '.particraft', 'result-sources');
      const key = createHash('sha256').update(jobId).digest('hex');
      const sourcePath = path.join(folder, `${key}.json`);
      const manifestPath = path.join(folder, `${key}.manifest.json`);
      try {
        const contained = (candidate: string) => {
          const relative = path.relative(fs.realpathSync(directory), fs.realpathSync(candidate));
          return (
            relative !== '..' && !relative.startsWith(`..${path.sep}`) && !path.isAbsolute(relative)
          );
        };
        if (!contained(sourcePath) || !contained(manifestPath))
          throw new Error('source outside project');
        const source = JSON.parse(fs.readFileSync(sourcePath, 'utf8'));
        const manifest = JSON.parse(fs.readFileSync(manifestPath, 'utf8'));
        const digest = (value: unknown) =>
          typeof value === 'string' && /^[a-f0-9]{64}$/.test(value);
        const provenance = manifest.provenance ?? {};
        if (
          source.schema !== 'particraft-readonly-result-source/v1' ||
          source.read_only !== true ||
          source.job_id !== jobId ||
          source.job_status !== 'succeeded' ||
          typeof source.workspace_id !== 'string' ||
          !source.workspace_id ||
          source.geometry_association !== 'unbound' ||
          typeof source.manifest_path !== 'string' ||
          path.relative(manifestPath, path.resolve(source.manifest_path)) !== '' ||
          manifest.job_id !== jobId ||
          manifest.complete !== true ||
          !digest(source.manifest_revision) ||
          source.manifest_revision !== manifest.revision ||
          (manifestRevision && source.manifest_revision !== manifestRevision) ||
          !digest(source.input_digest) ||
          source.input_digest !== provenance.input_digest ||
          !source.solver?.id ||
          !source.solver?.version ||
          !source.solver?.build ||
          !source.profile?.id ||
          !source.profile?.version ||
          !digest(source.profile?.schema_sha256) ||
          !isDeepStrictEqual(source.solver, provenance.solver) ||
          !isDeepStrictEqual(source.profile, provenance.profile)
        )
          throw new Error('incoherent public source');
        state.nativeResultView = {
          jobId,
          revision: state.revision + 1,
          readOnly: true,
          manifestRevision: manifest.revision,
        };
      } catch {
        throw new Error('当前对话没有该求解任务或可核验的只读结果来源，无法切换结果视图');
      }
    } else {
      state.nativeResultView = {
        jobId,
        revision: state.revision + 1,
        ...(manifestRevision ? { manifestRevision } : {}),
      };
    }
    if (rawSelection !== undefined)
      state.nativeResultView.fieldSelection = validateSelection(directory, jobId, manifestRevision, rawSelection);
    return this.save(directory, state);
  }
  showResult(directory: string, command: Omit<import('./types').ResultViewCommand, 'revision'>) {
    const state = this.read(directory);
    const authorityPath = path.join(
      directory,
      command.backend === 'compute' ? '.tianix-compute' : '.solver-api',
      'workspace.json'
    );
    const authority = fs.existsSync(authorityPath)
      ? JSON.parse(fs.readFileSync(authorityPath, 'utf8'))
      : {};
    if (
      !['mpm', 'compute'].includes(command.backend) ||
      !command.jobId ||
      authority.job_id !== command.jobId
    )
      throw new Error('结果不属于当前对话的当前任务');
    if (
      !Number.isSafeInteger(command.frame) ||
      command.frame < 0 ||
      typeof command.field !== 'string' ||
      !command.field ||
      typeof command.phase !== 'string'
    )
      throw new Error('结果显示参数无效');
    state.resultView = { ...command, revision: state.revision + 1 };
    state.resultViewReceipt = null;
    return this.save(directory, state);
  }
  exportResult(
    directory: string,
    request: Omit<
      import('./types').ResultExportCommand,
      'revision' | 'outputPath' | 'filename' | 'resolution'
    > & {
      resolution?: import('./types').ResultVideoResolution;
      filename?: string;
    }
  ) {
    const workspace = this.repository().resolve(directory);
    if (!workspace) throw new Error('请先在项目中建立对话');
    const state = this.read(directory);
    const authorityPath = path.join(
      workspace.path,
      request.backend === 'compute' ? '.tianix-compute' : '.solver-api',
      'workspace.json'
    );
    const authority = fs.existsSync(authorityPath)
      ? JSON.parse(fs.readFileSync(authorityPath, 'utf8'))
      : {};
    if (
      !['mpm', 'compute'].includes(request.backend) ||
      !request.jobId ||
      authority.job_id !== request.jobId
    )
      throw new Error('结果不属于当前对话的当前任务');
    if (!['webm', 'gif', 'mp4'].includes(request.format)) throw new Error('导出格式无效');
    if (!Number.isFinite(request.speed) || request.speed < 0.1 || request.speed > 10)
      throw new Error('播放速度必须在 0.1 到 10 倍之间');
    const resolution = request.resolution ?? 'source';
    if (!['source', '1080', '720', '480'].includes(resolution)) throw new Error('导出分辨率无效');
    const extension = request.format === 'gif' ? 'gif' : request.format;
    const requested = path.basename(String(request.filename ?? '').trim());
    const stem =
      (requested ? requested.replace(/\.[^.]*$/, '') : '结果动画')
        .replace(/[<>:"/\\|?*]/g, '_')
        .trim()
        .slice(0, 100) || '结果动画';
    const reportDir = path.join(workspace.path, 'reports');
    fs.mkdirSync(reportDir, { recursive: true });
    let filename = `${stem}.${extension}`;
    let outputPath = path.join(reportDir, filename);
    for (let index = 2; fs.existsSync(outputPath) && index < 1000; index += 1) {
      filename = `${stem}-${index}.${extension}`;
      outputPath = path.join(reportDir, filename);
    }
    state.resultExport = {
      ...request,
      resolution,
      filename,
      outputPath,
      revision: state.revision + 1,
    };
    state.resultExportReceipt = null;
    return this.save(directory, state);
  }
  resultDisplayed(directory: string, revision: number, error?: string) {
    const state = this.read(directory);
    if (state.resultView?.revision !== revision || state.resultViewReceipt?.revision === revision)
      return;
    state.resultViewReceipt = {
      revision,
      status: error ? 'failed' : 'displayed',
      ...(error ? { error: error.slice(0, 300) } : {}),
    };
    this.save(directory, state);
  }
  resultExported(directory: string, revision: number, outputPath?: string, error?: string) {
    const state = this.read(directory);
    if (
      state.resultExport?.revision !== revision ||
      state.resultExportReceipt?.revision === revision
    )
      return;
    const workspace = this.repository().resolve(directory);
    const expectedPath = state.resultExport?.outputPath
      ? path.resolve(state.resultExport.outputPath)
      : undefined;
    const reportedPath = outputPath ? path.resolve(outputPath) : expectedPath;
    if (reportedPath && expectedPath && reportedPath !== expectedPath)
      throw new Error('导出文件路径与当前任务不一致');
    const relative =
      workspace && reportedPath ? path.relative(workspace.path, reportedPath) : undefined;
    state.resultExportReceipt = {
      revision,
      status: error ? 'failed' : 'exported',
      ...(relative ? { path: relative.replaceAll(path.sep, '/') } : {}),
      ...(error ? { error: error.slice(0, 300) } : {}),
    };
    this.save(directory, state);
  }
  reference(directory: string, reference: Omit<GeometryReference, 'id'>) {
    const state = this.read(directory);
    if (reference.geometryId !== state.geometryId || state.editing)
      throw new Error('模型已更新，请重新选面');
    const item = { ...reference, id: randomUUID() };
    state.references.push(item);
    this.save(directory, state);
    return item;
  }
  removeReference(directory: string, referenceId: string) {
    const state = this.read(directory);
    state.references = state.references.filter((item) => item.id !== referenceId);
    this.save(directory, state);
  }
}
