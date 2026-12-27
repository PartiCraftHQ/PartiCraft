export type AutomationMode = 'automatic' | 'guided';
export type Checkpoint = 'geometry' | 'particles' | 'discretization' | 'physics' | 'review';
export interface ResultViewCommand {
  jobId: string;
  backend: 'mpm' | 'compute';
  field: string;
  phase: string;
  frame: number;
  revision: number;
}
export type ResultVideoFormat = 'webm' | 'gif' | 'mp4';
export type ResultVideoResolution = 'source' | '1080' | '720' | '480';
export interface ResultExportCommand {
  jobId: string;
  backend: 'mpm' | 'compute';
  phase: string;
  format: ResultVideoFormat;
  speed: number;
  resolution: ResultVideoResolution;
  outputPath: string;
  filename: string;
  revision: number;
}
export interface ResultExportReceipt {
  revision: number;
  status: 'exported' | 'failed';
  path?: string;
  error?: string;
}
export interface DecisionOption {
  label: string;
  description: string;
  action: 'continue' | 'revise';
}
export interface DecisionRequestEvidence {
  message_id: string;
  text: string;
  context_sha256: string;
}
export interface WorkflowDecision {
  id: string;
  stage: Checkpoint;
  subject: string;
  title: string;
  description: string;
  options: DecisionOption[];
  createdAt: string;
  /** Original durable human request supplied by the controlled tool, not card prose. */
  userRequest?: DecisionRequestEvidence;
}
export interface GeometryReference {
  id: string;
  geometryId: string;
  label: string;
  regionId: string;
}
export interface WorkflowState {
  version: 1;
  revision: number;
  mode: AutomationMode;
  modeExplicitlySet?: boolean;
  solver?: import('../compute/types').SolverInstallation;
  geometryId: string | null;
  validationId: string | null;
  particleSetId: string | null;
  particleSignature?: string | null;
  approvals: Partial<Record<Checkpoint, string>>;
  pending: WorkflowDecision | null;
  history: Array<
    WorkflowDecision & {
      answer: string;
      accepted: boolean;
      answeredAt: string;
      reviewBasis?: 'parameters';
    }
  >;
  references: GeometryReference[];
  activeReferences: GeometryReference[];
  display: { geometryId: string; regionIds: string[]; particles: boolean; revision: number } | null;
  displayedRevision: number | null;
  resultView?: ResultViewCommand | null;
  nativeResultView?: {
    fieldSelection?: import('../geometry/nativeFields').FieldSelection;
    jobId: string;
    revision: number;
    readOnly?: true;
    manifestRevision?: string;
  } | null;
  resultViewReceipt?: { revision: number; status: 'displayed' | 'failed'; error?: string } | null;
  resultExport?: ResultExportCommand | null;
  resultExportReceipt?: ResultExportReceipt | null;
  editing: boolean;
  toolLease: string | null;
  allowedImports?: string[];
  lastToolError?: string;
  intentRevision?: number;
}
export interface WorkflowAPI {
  extension(): Promise<{ command: string; args: string[] }>;
  stageAttachments(paths: string[]): Promise<void>;
  read(directory: string): Promise<WorkflowState>;
  setMode(directory: string, mode: AutomationMode): Promise<WorkflowState>;
  answer(
    directory: string,
    decisionId: string,
    option: number | null,
    custom: string,
    parameterOnly?: boolean
  ): Promise<string>;
  beginTurn(directory: string): Promise<WorkflowState>;
  invalidateIntent(directory: string): Promise<WorkflowState>;
  reference(
    directory: string,
    reference: Omit<GeometryReference, 'id'>
  ): Promise<GeometryReference>;
  removeReference(directory: string, referenceId: string): Promise<void>;
  displayed(directory: string, revision: number): Promise<void>;
  resultDisplayed(directory: string, revision: number, error?: string): Promise<void>;
  resultExported(directory: string, revision: number, path?: string, error?: string): Promise<void>;
}
