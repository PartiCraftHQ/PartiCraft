import type { SolverInstallation } from '../compute/types';
import { WorkflowStore } from '../workflow/workflowStore';
import { projectRepository } from './projects';

export const workflowStore = new WorkflowStore(projectRepository);
export const draftSolvers = new Map<number, SolverInstallation>();
// The existing preload forwards one argument verbatim. Keep string[] callers
// working while newer callers bind the grant to a workspace or new session.
export interface AttachmentStage {
  paths: string[];
  directory?: string;
  sessionId?: string;
  token: string;
  revoke?: boolean;
}

export const stagedGeometryAttachments = new Map<number, Map<string, AttachmentStage[]>>();
