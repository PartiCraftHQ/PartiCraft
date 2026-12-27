import { defineMessages, type useIntl } from '../i18n';
import { routingMessages } from './settings/models/routingPresentation';

type MessageDescriptor = { id: string; defaultMessage: string };

export const toolActivityMessages = defineMessages({
  readFile: { id: 'toolCallWithResponse.activity.readFile', defaultMessage: 'Read file' },
  writeFile: { id: 'toolCallWithResponse.activity.writeFile', defaultMessage: 'Create file' },
  editFile: { id: 'toolCallWithResponse.activity.editFile', defaultMessage: 'Update file' },
  script: { id: 'toolCallWithResponse.activity.script', defaultMessage: 'Run project script' },
  search: { id: 'toolCallWithResponse.activity.search', defaultMessage: 'Search' },
  sheet: { id: 'toolCallWithResponse.activity.sheet', defaultMessage: 'Work with spreadsheet' },
  document: { id: 'toolCallWithResponse.activity.document', defaultMessage: 'Work with document' },
  remember: { id: 'toolCallWithResponse.activity.remember', defaultMessage: 'Save context' },
  recall: { id: 'toolCallWithResponse.activity.recall', defaultMessage: 'Read saved context' },
  capture: { id: 'toolCallWithResponse.activity.capture', defaultMessage: 'Capture screen' },
  delegate: { id: 'toolCallWithResponse.activity.delegate', defaultMessage: 'Run delegated task' },
  load: { id: 'toolCallWithResponse.activity.load', defaultMessage: 'Load resource' },
  interfaceDocumentation: {
    id: 'toolCallWithResponse.activity.interfaceDocumentation',
    defaultMessage: 'Read interface documentation',
  },
  outputReady: {
    id: 'toolCallWithResponse.activity.outputReady',
    defaultMessage: 'Prepare response',
  },
  interact: {
    id: 'toolCallWithResponse.activity.interact',
    defaultMessage: 'Interact with application',
  },
  tool: { id: 'toolCallWithResponse.activity.tool', defaultMessage: 'Run tool' },
  browse: { id: 'toolCallWithResponse.activity.browse', defaultMessage: 'Browse project files' },
  intent: { id: 'toolCallWithResponse.activity.intent', defaultMessage: 'Record request intent' },
  decision: {
    id: 'toolCallWithResponse.activity.decision',
    defaultMessage: 'Ask for confirmation',
  },
  validate: {
    id: 'toolCallWithResponse.activity.validate',
    defaultMessage: 'Validate simulation input',
  },
  cancel: { id: 'toolCallWithResponse.activity.cancel', defaultMessage: 'Cancel simulation' },
  inspect: {
    id: 'toolCallWithResponse.activity.inspect',
    defaultMessage: 'Inspect current geometry',
  },
  capabilities: {
    id: 'toolCallWithResponse.activity.capabilities',
    defaultMessage: 'Check available simulation capabilities',
  },
  numericCheck: { id: 'workNumeric.action', defaultMessage: 'Check numerical values' },
  inspectImage: { id: 'workVision.action', defaultMessage: 'Inspect image' },
  mpmCreate: { id: 'mpm.tool.create', defaultMessage: 'Create model' },
  mpmImport: { id: 'mpm.tool.import', defaultMessage: 'Import geometry' },
  mpmRun: { id: 'mpm.tool.run', defaultMessage: 'Compute current model' },
  mpmStatus: { id: 'mpm.tool.status', defaultMessage: 'Check simulation progress' },
  mpmResults: { id: 'mpm.tool.results', defaultMessage: 'View simulation results' },
  workspaceMode: { id: 'mpm.tool.workspace.mode', defaultMessage: 'Switch workspace' },
  engineeringState: { id: 'mpm.tool.engineering.state', defaultMessage: 'Check engineering state' },
  engineeringContext: {
    id: 'mpm.tool.engineering.context',
    defaultMessage: 'Read engineering context',
  },
  conversationModels: {
    id: 'mpm.tool.conversation.models',
    defaultMessage: 'Find conversation models',
  },
  engineeringPlan: { id: 'mpm.tool.engineering.plan', defaultMessage: 'Organize analysis' },
  engineeringArtifact: {
    id: 'mpm.tool.engineering.artifact',
    defaultMessage: 'Register engineering output',
  },
  mpmExport: { id: 'mpm.tool.export', defaultMessage: 'Export result file' },
  mpmPlot: { id: 'mpm.tool.plot', defaultMessage: 'Plot result curve' },
  nativeEnvironment: {
    id: 'mpm.tool.native.environment',
    defaultMessage: 'Check modeling environment',
  },
  nativeScript: { id: 'mpm.tool.native.script', defaultMessage: 'Run native modeling script' },
  nativeProgress: { id: 'mpm.tool.native.progress', defaultMessage: 'Check modeling progress' },
  nativeCancel: { id: 'mpm.tool.native.cancel', defaultMessage: 'Cancel modeling' },
  projectProgress: {
    id: 'mpm.tool.project.progress',
    defaultMessage: 'Check project task progress',
  },
  projectCancel: { id: 'mpm.tool.project.cancel', defaultMessage: 'Cancel project task' },
  projectLog: { id: 'mpm.tool.project.log', defaultMessage: 'Read project script log' },
  cartesianGrid: {
    id: 'mpm.tool.discretization.grid',
    defaultMessage: 'Generate orthogonal grid',
  },
  interiorParticles: {
    id: 'mpm.tool.discretization.particles',
    defaultMessage: 'Generate interior particles',
  },
  discretizationProgress: {
    id: 'mpm.tool.discretization.progress',
    defaultMessage: 'Check discretization progress',
  },
  discretizationCancel: {
    id: 'mpm.tool.discretization.cancel',
    defaultMessage: 'Cancel discretization',
  },
  discretizationResume: {
    id: 'mpm.tool.discretization.resume',
    defaultMessage: 'Resume discretization task',
  },
  discretizationShow: {
    id: 'mpm.tool.discretization.show',
    defaultMessage: 'Show grid and particles',
  },
  precisionCapabilities: {
    id: 'mpm.tool.precision.capabilities',
    defaultMessage: 'Check precision modeling capabilities',
  },
  precisionListDocs: {
    id: 'mpm.tool.precision.listDocs',
    defaultMessage: 'List precision modeling documents',
  },
  precisionSelection: {
    id: 'mpm.tool.precision.selection',
    defaultMessage: 'Check selected model faces',
  },
  precisionGetDoc: {
    id: 'mpm.tool.precision.getDoc',
    defaultMessage: 'Read precision modeling document',
  },
  precisionCreatePlate: {
    id: 'mpm.tool.precision.createPlate',
    defaultMessage: 'Create perforated plate model',
  },
  precisionMoveFace: {
    id: 'mpm.tool.precision.moveFace',
    defaultMessage: 'Offset model face',
  },
  precisionCreateModel: {
    id: 'mpm.tool.precision.createModel',
    defaultMessage: 'Create precision 3D model',
  },
  precisionAppendFeature: {
    id: 'mpm.tool.precision.appendFeature',
    defaultMessage: 'Add modeling feature',
  },
  precisionReplaceFeature: {
    id: 'mpm.tool.precision.replaceFeature',
    defaultMessage: 'Update modeling feature',
  },
  precisionSetParam: {
    id: 'mpm.tool.precision.setParam',
    defaultMessage: 'Update model parameter',
  },
  precisionReplaceModel: {
    id: 'mpm.tool.precision.replaceModel',
    defaultMessage: 'Rebuild precision 3D model',
  },
  precisionImport: {
    id: 'mpm.tool.precision.import',
    defaultMessage: 'Import precision CAD geometry',
  },
  precisionExport: {
    id: 'mpm.tool.precision.export',
    defaultMessage: 'Export precision CAD geometry',
  },
  precisionDiscretize: {
    id: 'mpm.tool.precision.discretize',
    defaultMessage: 'Discretize precision model',
  },
  precisionMesh: {
    id: 'mpm.tool.precision.mesh',
    defaultMessage: 'Generate 3D volume mesh',
  },
  envCapabilities: {
    id: 'mpm.tool.env.capabilities',
    defaultMessage: 'Check GPU & compute environment',
  },
  envConfigureCompute: {
    id: 'mpm.tool.env.configureCompute',
    defaultMessage: 'Configure compute environment',
  },
  envConfigureGpu: {
    id: 'mpm.tool.env.configureGpu',
    defaultMessage: 'Configure GPU rendering',
  },
  webSearch: {
    id: 'mpm.tool.web.search',
    defaultMessage: 'Search the web',
  },
  webFetch: {
    id: 'mpm.tool.web.fetch',
    defaultMessage: 'Read web page',
  },
  modelReceipt: {
    id: 'mpm.tool.modelReceipt',
    defaultMessage: 'Read model receipt',
  },
  inputPreview: {
    id: 'mpm.tool.inputPreview',
    defaultMessage: 'Preview initial particles & grid',
  },
  motionPreview: {
    id: 'mpm.tool.motionPreview',
    defaultMessage: 'Update motion preview',
  },
  resultVideoExport: {
    id: 'mpm.tool.videoExport',
    defaultMessage: 'Export result video',
  },
  resultVideoStatus: {
    id: 'mpm.tool.videoStatus',
    defaultMessage: 'Check video export progress',
  },
  resultVideoCancel: {
    id: 'mpm.tool.videoCancel',
    defaultMessage: 'Cancel video export',
  },
  resultView: {
    id: 'mpm.tool.resultView',
    defaultMessage: 'Update result view',
  },
  materialSchema: {
    id: 'mpm.tool.materialSchema',
    defaultMessage: 'Read material schema',
  },
  cadSemantics: {
    id: 'mpm.tool.cadSemantics',
    defaultMessage: 'Inspect CAD semantics',
  },
  femModel: {
    id: 'mpm.tool.femModel',
    defaultMessage: 'Prepare FEM solver input',
  },
  femCheck: {
    id: 'mpm.tool.femCheck',
    defaultMessage: 'Check FEM solver input',
  },
  femEdit: {
    id: 'mpm.tool.femEdit',
    defaultMessage: 'Update FEM solver input',
  },
  transformGeometry: {
    id: 'mpm.tool.transformGeometry',
    defaultMessage: 'Transform geometry',
  },
  createRegion: {
    id: 'mpm.tool.createRegion',
    defaultMessage: 'Create selection region',
  },
  getRegion: {
    id: 'mpm.tool.getRegion',
    defaultMessage: 'Read selection region',
  },
  showRegion: {
    id: 'mpm.tool.showRegion',
    defaultMessage: 'Highlight selection region',
  },
  setBoundary: {
    id: 'mpm.tool.setBoundary',
    defaultMessage: 'Set boundary condition',
  },
  importCase: {
    id: 'mpm.tool.importCase',
    defaultMessage: 'Import solver case',
  },
  composeCase: {
    id: 'mpm.tool.composeCase',
    defaultMessage: 'Assemble & validate solver case',
  },
});

const isRecord = (value: unknown): value is Record<string, unknown> =>
  typeof value === 'object' && value !== null && !Array.isArray(value);

export const getToolBaseName = (toolCallName: string): string => {
  const lastIndex = toolCallName.lastIndexOf('__');
  return lastIndex === -1 ? toolCallName : toolCallName.substring(lastIndex + 2);
};

const STUDIO_TOOL_LABELS: Record<string, MessageDescriptor> = {
  get_geometry_environment: toolActivityMessages.nativeEnvironment,
  get_workflow: toolActivityMessages.engineeringState,
  get_engineering_context: toolActivityMessages.engineeringContext,
  find_project_conversations: toolActivityMessages.conversationModels,
  interpret_user_request: toolActivityMessages.intent,
  request_decision: toolActivityMessages.decision,
  create_heightfield_solid: toolActivityMessages.mpmCreate,
  run_native_geometry: toolActivityMessages.nativeScript,
  import_native_geometry: toolActivityMessages.mpmImport,
  get_geometry_task: toolActivityMessages.nativeProgress,
  cancel_geometry_task: toolActivityMessages.nativeCancel,
  read_model_receipt: toolActivityMessages.modelReceipt,
  run_project_python: toolActivityMessages.script,
  get_project_python_task: toolActivityMessages.projectProgress,
  cancel_project_python_task: toolActivityMessages.projectCancel,
  read_project_python_log: toolActivityMessages.projectLog,
  create_cartesian_grid: toolActivityMessages.cartesianGrid,
  fill_geometry_particles: toolActivityMessages.interiorParticles,
  get_discretization_task: toolActivityMessages.discretizationProgress,
  cancel_discretization_task: toolActivityMessages.discretizationCancel,
  resume_discretization_task: toolActivityMessages.discretizationResume,
  show_discretization: toolActivityMessages.discretizationShow,
  get_solver_capabilities: toolActivityMessages.capabilities,
  get_solver_profile: toolActivityMessages.readFile,
  get_material_schema: toolActivityMessages.materialSchema,
  import_solver_case: toolActivityMessages.importCase,
  compose_solver_case: toolActivityMessages.composeCase,
  register_solver_asset: toolActivityMessages.load,
  validate_solver_input: toolActivityMessages.validate,
  submit_solver_job: toolActivityMessages.mpmRun,
  get_solver_job: toolActivityMessages.mpmStatus,
  cancel_solver_job: toolActivityMessages.cancel,
  get_solver_results: toolActivityMessages.mpmResults,
  show_solver_result: toolActivityMessages.mpmResults,
  open_solver_result: toolActivityMessages.mpmResults,
  show_solver_input_preview: toolActivityMessages.inputPreview,
  set_result_view: toolActivityMessages.resultView,
  export_result_video: toolActivityMessages.resultVideoExport,
  get_result_export: toolActivityMessages.resultVideoStatus,
  cancel_result_export: toolActivityMessages.resultVideoCancel,
  set_motion_preview: toolActivityMessages.motionPreview,
  show_motion_preview: toolActivityMessages.motionPreview,
  get_engineering_state: toolActivityMessages.engineeringState,
  register_analysis_plan: toolActivityMessages.engineeringPlan,
  register_engineering_artifact: toolActivityMessages.engineeringArtifact,
  set_workspace_mode: toolActivityMessages.workspaceMode,
  capture_view: toolActivityMessages.capture,
  create_model: toolActivityMessages.mpmCreate,
  import_geometry: toolActivityMessages.mpmImport,
  run_simulation: toolActivityMessages.mpmRun,
  run_geometry_simulation: toolActivityMessages.mpmRun,
  submit_job: toolActivityMessages.mpmRun,
  get_job_status: toolActivityMessages.mpmStatus,
  get_results: toolActivityMessages.mpmResults,
  download_result: toolActivityMessages.mpmExport,
  download_solver_artifacts: toolActivityMessages.mpmExport,
  plot_result_curve: toolActivityMessages.mpmPlot,
  inspect_project_image: toolActivityMessages.inspectImage,
  get_precision_cad_capabilities: toolActivityMessages.precisionCapabilities,
  list_precision_cad_documents: toolActivityMessages.precisionListDocs,
  get_precision_cad_selection: toolActivityMessages.precisionSelection,
  get_precision_cad_document: toolActivityMessages.precisionGetDoc,
  create_precision_cad_plate: toolActivityMessages.precisionCreatePlate,
  move_precision_cad_face: toolActivityMessages.precisionMoveFace,
  create_precision_cad_model: toolActivityMessages.precisionCreateModel,
  append_precision_cad_feature: toolActivityMessages.precisionAppendFeature,
  replace_precision_cad_feature: toolActivityMessages.precisionReplaceFeature,
  set_precision_cad_parameter: toolActivityMessages.precisionSetParam,
  replace_precision_cad_model: toolActivityMessages.precisionReplaceModel,
  import_precision_cad_geometry: toolActivityMessages.precisionImport,
  export_precision_cad_geometry: toolActivityMessages.precisionExport,
  discretize_precision_cad_geometry: toolActivityMessages.precisionDiscretize,
  mesh_precision_cad_geometry: toolActivityMessages.precisionMesh,
  get_environment_capabilities: toolActivityMessages.envCapabilities,
  configure_compute_environment: toolActivityMessages.envConfigureCompute,
  configure_gpu_rendering: toolActivityMessages.envConfigureGpu,
  web_search: toolActivityMessages.webSearch,
  fetch_web_page: toolActivityMessages.webFetch,
  inspect_cad_semantics: toolActivityMessages.cadSemantics,
  create_abaqus_input: toolActivityMessages.femModel,
  create_fem_model: toolActivityMessages.femModel,
  check_abaqus_input: toolActivityMessages.femCheck,
  check_solver_input: toolActivityMessages.femCheck,
  inspect_abaqus_input: toolActivityMessages.femCheck,
  edit_abaqus_input: toolActivityMessages.femEdit,
  transform_geometry: toolActivityMessages.transformGeometry,
  create_region: toolActivityMessages.createRegion,
  get_region: toolActivityMessages.getRegion,
  show_region: toolActivityMessages.showRegion,
  prepare_particles: toolActivityMessages.interiorParticles,
  set_surface_boundary: toolActivityMessages.setBoundary,
};

function resolveToolDescriptor(input: unknown): {
  descriptor: MessageDescriptor;
  isGeneric: boolean;
  rawName?: string;
} {
  if (!isRecord(input) || typeof input.name !== 'string') {
    return { descriptor: toolActivityMessages.tool, isGeneric: true };
  }
  const args = isRecord(input.arguments) ? input.arguments : {};
  const toolName = getToolBaseName(input.name);
  const reference = String(args.path ?? args.uri ?? '');
  if (
    toolName === 'load_skill' ||
    (['read', 'load', 'text_editor'].includes(toolName) &&
      (toolName !== 'text_editor' || args.command === 'view') &&
      (/^skill:\/\//i.test(reference) || /(?:^|[\\/])SKILL\.md$/i.test(reference)))
  ) {
    return { descriptor: toolActivityMessages.interfaceDocumentation, isGeneric: false };
  }

  const studioLabel = STUDIO_TOOL_LABELS[toolName];
  if (studioLabel) {
    return { descriptor: studioLabel, isGeneric: false };
  }

  switch (toolName) {
    case 'text_editor':
      return {
        descriptor:
          args.command === 'view'
            ? toolActivityMessages.readFile
            : args.command === 'write'
              ? toolActivityMessages.writeFile
              : toolActivityMessages.editFile,
        isGeneric: false,
      };
    case 'shell':
    case 'execute_typescript':
      return { descriptor: toolActivityMessages.script, isGeneric: false };
    case 'search':
    case 'search_tools':
      return { descriptor: toolActivityMessages.search, isGeneric: false };
    case 'tree':
      return { descriptor: toolActivityMessages.browse, isGeneric: false };
    case 'read':
      return { descriptor: toolActivityMessages.readFile, isGeneric: false };
    case 'create_file':
      return { descriptor: toolActivityMessages.writeFile, isGeneric: false };
    case 'update_file':
      return { descriptor: toolActivityMessages.editFile, isGeneric: false };
    case 'sheets_tool':
      return { descriptor: toolActivityMessages.sheet, isGeneric: false };
    case 'docs_tool':
      return { descriptor: toolActivityMessages.document, isGeneric: false };
    case 'remember_memory':
      return { descriptor: toolActivityMessages.remember, isGeneric: false };
    case 'retrieve_memories':
      return { descriptor: toolActivityMessages.recall, isGeneric: false };
    case 'screen_capture':
      return { descriptor: toolActivityMessages.capture, isGeneric: false };
    case 'delegate':
      return { descriptor: toolActivityMessages.delegate, isGeneric: false };
    case 'load':
    case 'load_tool_schemas':
      return { descriptor: toolActivityMessages.load, isGeneric: false };
    case 'final_output':
      return { descriptor: toolActivityMessages.outputReady, isGeneric: false };
    case 'computer_control':
      return { descriptor: toolActivityMessages.interact, isGeneric: false };
    case 'validate_input':
      return { descriptor: toolActivityMessages.validate, isGeneric: false };
    case 'cancel_job':
      return { descriptor: toolActivityMessages.cancel, isGeneric: false };
    case 'inspect_geometry':
      return { descriptor: toolActivityMessages.inspect, isGeneric: false };
    case 'get_capabilities':
      return { descriptor: toolActivityMessages.capabilities, isGeneric: false };
    case 'request_model_upgrade':
      return { descriptor: routingMessages.adjustDepth, isGeneric: false };
    case 'handoff_execution':
      return { descriptor: routingMessages.handoffExecution, isGeneric: false };
    case 'evaluate_numeric_expressions':
      return { descriptor: toolActivityMessages.numericCheck, isGeneric: false };
    case 'inspect_image':
      return { descriptor: toolActivityMessages.inspectImage, isGeneric: false };
    default:
      return { descriptor: toolActivityMessages.tool, isGeneric: true, rawName: input.name };
  }
}

function extractExplicitStageTitle(input: unknown): string | undefined {
  if (!isRecord(input) || typeof input.name !== 'string') return undefined;
  if (!isRecord(input.arguments)) return undefined;
  const baseName = getToolBaseName(input.name);
  if (baseName === 'run_project_python' || baseName === 'run_native_geometry') {
    const rawTitle = input.arguments.title;
    if (typeof rawTitle !== 'string') return undefined;
    const trimmed = rawTitle.trim();
    // A stage title is public copy, never a fallback for serialized arguments.
    return trimmed && !/^(?:\{|\[|```)|[\r\n]/.test(trimmed) ? trimmed : undefined;
  }
  if (baseName === 'web_search') {
    const rawQuery = input.arguments.query;
    if (typeof rawQuery !== 'string') return undefined;
    const trimmed = rawQuery.trim();
    return trimmed.length > 0 ? trimmed.slice(0, 48) : undefined;
  }
  if (baseName === 'fetch_web_page') {
    const rawUrl = input.arguments.url;
    if (typeof rawUrl !== 'string') return undefined;
    try {
      return new URL(rawUrl.trim()).hostname || undefined;
    } catch {
      return undefined;
    }
  }
  return undefined;
}

export function toolActivityDescription(input: unknown, intl: ReturnType<typeof useIntl>): string {
  const base = intl.formatMessage(resolveToolDescriptor(input).descriptor);
  const stageTitle = extractExplicitStageTitle(input);
  return stageTitle ? `${base} · ${stageTitle}` : base;
}

/**
 * Grouping key for consecutive work timeline entries:
 * - Known tools merge across consecutive calls sharing the same localized action.
 * - Unknown tools only merge when their raw tool names match identically,
 *   never collapsing distinct unknown operations behind a generic label.
 */
export function toolActivityGroupKey(input: unknown): string | undefined {
  if (!isRecord(input) || typeof input.name !== 'string') return undefined;
  const resolved = resolveToolDescriptor(input);
  const stageTitle = extractExplicitStageTitle(input);
  if (!resolved.isGeneric) {
    return stageTitle ? `${resolved.descriptor.id}:${stageTitle}` : resolved.descriptor.id;
  }
  return `raw:${resolved.rawName ?? input.name}`;
}
