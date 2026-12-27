export interface ProjectArchiveBinding {
  path: string;
  sha256: string;
  revision: number;
}

export interface ProjectRecord {
  temporary?: boolean;
  id: string;
  name: string;
  rootPath: string;
  createdAt: string;
  updatedAt: string;
  archive?: ProjectArchiveBinding;
}

export interface ConversationWorkspace {
  project: ProjectRecord;
  path: string;
  seed: string;
  sessionId?: string;
}

export interface ProjectRegistry {
  projects: ProjectRecord[];
  activeProjectId?: string;
}

export type ArchiveAction = 'importConversation' | 'exportProject' | 'exportConversation';
export type OpenedProject = ProjectRecord & { resumeSessionId?: string };

export interface ProjectAPI {
  onArchiveAction?(callback: (action: ArchiveAction) => void): () => void;
  exportConversation?(workingDir: string, sessionId: string, title: string, includeResults: boolean): Promise<string | null>;
  onOpenRequested?(callback: (fromLaunch?: boolean) => void): () => void;
  onSaveRequested?(callback: () => void): () => void;
  openArchive?(temporary?: boolean, fromLaunch?: boolean): Promise<OpenedProject | null>;
  createArchive?(name: string, targetFilePath?: string): Promise<ProjectRecord | null>;
  autoSyncArchive?(workingDirOrRoot: string): Promise<void>;
  saveArchive?(rootPath: string, copy?: boolean, includeResults?: boolean): Promise<string | null>;
  list(): Promise<ProjectRegistry>;
  open(rootPath: string, name?: string): Promise<ProjectRecord>;
  prepare(rootPath: string, options?: { temporary?: boolean }): Promise<ConversationWorkspace>;
  bind(path: string, sessionId: string): Promise<void>;
  resolve(workingDir: string): Promise<ConversationWorkspace | null>;
  revealFile(workingDir: string, sessionId: string, filePath: string): Promise<void>;
  reveal(rootPath: string): Promise<void>;
  rename(rootPath: string, name: string): Promise<ProjectRecord>;
  remove(rootPath: string, deleteFiles?: boolean): Promise<void>;
  export(rootPath: string, destination: string): Promise<string>;
  revealConversation(directory: string): Promise<void>;
  readState(workingDir: string, knownRevision?: string): Promise<Record<string, unknown>>;
}
