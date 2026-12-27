import fs from 'node:fs';
import path from 'node:path';
import { randomUUID } from 'node:crypto';
import type { ProjectRepository } from '../projects/projectRepository';
import type { JobContinuation, JobRef, ManagedJob } from '../jobs/types';

const CONTINUATION_FILE_RE = /^(?:job|run)-[a-f0-9]+\.json$/;

interface CachedFileStat {
  name: string;
  mtimeMs: number;
  size: number;
}

interface CachedContinuationFolder {
  projectId: string;
  dirMtimeMs: number;
  files: CachedFileStat[];
  records: JobContinuation[];
}

function cloneContinuation(record: JobContinuation): JobContinuation {
  return {
    ...record,
    constraints: { ...record.constraints },
    ...(record.event ? { event: { ...record.event } } : {}),
  };
}

/** Follow-up intent only. Job status and result revisions stay service-owned. */
export class JobContinuationStore {
  private owner = randomUUID();
  private folderCache = new Map<string, CachedContinuationFolder>();

  constructor(private repository: () => ProjectRepository) {}

  private invalidateFolder(folder: string) {
    this.folderCache.delete(path.resolve(folder));
  }

  invalidate(directory?: string) {
    if (!directory) {
      this.folderCache.clear();
      return;
    }
    this.invalidateFolder(path.join(directory, '.particraft', 'continuations'));
  }

  private read(directory: string, jobId: string) {
    const file = path.join(directory, '.particraft', 'continuations', `${jobId}.json`);
    if (!fs.existsSync(file)) return null;
    if (!fs.realpathSync(file).startsWith(fs.realpathSync(directory) + path.sep))
      throw new Error('Continuation record is outside its conversation');
    return { file, value: JSON.parse(fs.readFileSync(file, 'utf8')) as JobContinuation };
  }

  private save(file: string, value: JobContinuation) {
    value.updated_at = new Date().toISOString();
    const temporary = `${file}.${randomUUID()}.tmp`;
    fs.writeFileSync(temporary, JSON.stringify(value, null, 2));
    fs.renameSync(temporary, file);
    this.invalidateFolder(path.dirname(file));
  }

  write(value: JobContinuation): JobContinuation {
    const folder = path.join(value.directory, '.particraft', 'continuations');
    fs.mkdirSync(folder, { recursive: true });
    if (!fs.realpathSync(folder).startsWith(fs.realpathSync(value.directory) + path.sep)) {
      throw new Error('Continuation directory is outside its conversation');
    }
    const file = path.join(folder, `${value.job_id}.json`);
    const next = cloneContinuation(value);
    this.save(file, next);
    return next;
  }

  remove(directory: string, jobId: string): boolean {
    const folder = path.join(directory, '.particraft', 'continuations');
    const file = path.join(folder, `${jobId}.json`);
    this.invalidateFolder(folder);
    if (!fs.existsSync(file)) return false;
    if (!fs.realpathSync(file).startsWith(fs.realpathSync(directory) + path.sep)) {
      throw new Error('Continuation record is outside its conversation');
    }
    fs.rmSync(file, { force: true });
    this.invalidateFolder(folder);
    return true;
  }

  private isFolderCacheValid(
    folder: string,
    projectId: string,
    dirMtimeMs: number
  ): CachedContinuationFolder | null {
    const cached = this.folderCache.get(path.resolve(folder));
    if (!cached || cached.projectId !== projectId || cached.dirMtimeMs !== dirMtimeMs) {
      return null;
    }
    for (const fileStat of cached.files) {
      try {
        const stat = fs.statSync(path.join(folder, fileStat.name));
        if (stat.mtimeMs !== fileStat.mtimeMs || stat.size !== fileStat.size) {
          return null;
        }
      } catch {
        return null;
      }
    }
    return cached;
  }

  list(): JobContinuation[] {
    const records: JobContinuation[] = [];
    const seenFolders = new Set<string>();
    const repo = this.repository();
    const registry = repo.list();
    const resolveWorkspace = (directory: string) =>
      typeof repo.resolveReadOnly === 'function'
        ? repo.resolveReadOnly(directory, registry)
        : repo.resolve(directory);

    for (const project of registry.projects) {
      const conversations = path.join(project.rootPath, 'conversations');
      if (!fs.existsSync(conversations)) continue;
      for (const entry of fs.readdirSync(conversations, { withFileTypes: true })) {
        if (!entry.isDirectory()) continue;
        const directory = path.join(conversations, entry.name);
        const folder = path.join(directory, '.particraft', 'continuations');
        let folderStat: fs.Stats;
        try {
          folderStat = fs.statSync(folder);
        } catch {
          this.invalidateFolder(folder);
          continue;
        }
        if (!folderStat.isDirectory()) continue;
        const cacheKey = path.resolve(folder);
        seenFolders.add(cacheKey);

        const cached = this.isFolderCacheValid(folder, project.id, folderStat.mtimeMs);
        if (cached) {
          for (const item of cached.records) {
            records.push(cloneContinuation(item));
          }
          continue;
        }

        const names = fs
          .readdirSync(folder)
          .filter((name) => CONTINUATION_FILE_RE.test(name));
        if (names.length === 0) {
          this.folderCache.set(cacheKey, {
            projectId: project.id,
            dirMtimeMs: folderStat.mtimeMs,
            files: [],
            records: [],
          });
          continue;
        }

        let workspace: ReturnType<typeof resolveWorkspace> = null;
        try {
          workspace = resolveWorkspace(directory);
        } catch {
          workspace = null;
        }

        const folderRecords: JobContinuation[] = [];
        const fileStats: CachedFileStat[] = [];
        let mutatedDuringScan = false;

        for (const name of names) {
          try {
            const record = this.read(directory, name.slice(0, -5));
            if (record) {
              const stat = fs.statSync(record.file);
              fileStats.push({ name, mtimeMs: stat.mtimeMs, size: stat.size });
            }
            if (!record || !workspace) continue;
            const value = record.value;
            if (
              value.sessionId !== workspace.sessionId ||
              value.projectId !== project.id ||
              value.directory !== workspace.path ||
              value.job_id !== name.slice(0, -5)
            )
              continue;
            if (value.state === 'running' && value.owner !== this.owner) {
              // A prompt may already have performed side effects. Do not replay an uncertain dispatch.
              value.state = 'interrupted';
              this.save(record.file, value);
              mutatedDuringScan = true;
            }
            folderRecords.push(cloneContinuation(value));
            records.push(value);
          } catch (error) {
            console.warn('Unable to read continuation', directory, name, String(error));
          }
        }

        if (!mutatedDuringScan) {
          this.folderCache.set(cacheKey, {
            projectId: project.id,
            dirMtimeMs: folderStat.mtimeMs,
            files: fileStats,
            records: folderRecords,
          });
        } else {
          try {
            const refreshedDirStat = fs.statSync(folder);
            const refreshedFiles = names
              .map((name) => {
                try {
                  const st = fs.statSync(path.join(folder, name));
                  return { name, mtimeMs: st.mtimeMs, size: st.size };
                } catch {
                  return null;
                }
              })
              .filter((item): item is CachedFileStat => item !== null);
            this.folderCache.set(cacheKey, {
              projectId: project.id,
              dirMtimeMs: refreshedDirStat.mtimeMs,
              files: refreshedFiles,
              records: folderRecords.map(cloneContinuation),
            });
          } catch {
            this.invalidateFolder(folder);
          }
        }
      }
    }

    for (const key of this.folderCache.keys()) {
      if (!seenFolders.has(key)) {
        this.folderCache.delete(key);
      }
    }
    return records;
  }

  cancelSession(sessionId: string) {
    const repo = this.repository();
    const registry = repo.list();
    const resolveWorkspace = (directory: string) =>
      typeof repo.resolveReadOnly === 'function'
        ? repo.resolveReadOnly(directory, registry)
        : repo.resolve(directory);
    for (const project of registry.projects) {
      const folder = path.join(project.rootPath, 'conversations');
      if (!fs.existsSync(folder)) continue;
      for (const entry of fs.readdirSync(folder, { withFileTypes: true })) {
        if (!entry.isDirectory()) continue;
        const workspace = resolveWorkspace(path.join(folder, entry.name));
        if (workspace?.sessionId !== sessionId) continue;
        const workflowFile = path.join(workspace.path, '.mpm-studio', 'workflow.json');
        const workflow = fs.existsSync(workflowFile)
          ? JSON.parse(fs.readFileSync(workflowFile, 'utf8'))
          : { intentRevision: 0 };
        const records = path.join(workspace.path, '.particraft', 'continuations');
        fs.mkdirSync(records, { recursive: true });
        const file = path.join(records, 'revoked.json');
        if (!fs.realpathSync(records).startsWith(fs.realpathSync(workspace.path) + path.sep))
          throw new Error('Continuation directory is outside its conversation');
        const temporary = `${file}.${randomUUID()}.tmp`;
        fs.writeFileSync(
          temporary,
          JSON.stringify({ intentRevision: workflow.intentRevision ?? 0 })
        );
        fs.renameSync(temporary, file);
        this.invalidateFolder(records);
      }
    }
    for (const record of this.list())
      if (record.sessionId === sessionId && ['waiting', 'running'].includes(record.state))
        this.transition(record, record.id, 'cancelled');
    return { cancelled: true };
  }

  observe(intent: JobContinuation, job: ManagedJob): JobContinuation {
    if (
      intent.backend !== job.backend ||
      intent.job_id !== job.job_id ||
      intent.sessionId !== job.sessionId ||
      intent.projectId !== job.projectId ||
      !['succeeded', 'completed', 'failed', 'cancelled', 'interrupted'].includes(job.status)
    )
      return intent;
    const record = this.read(intent.directory, intent.job_id);
    if (!record || record.value.id !== intent.id || record.value.state !== 'waiting') return intent;
    const id = `${job.backend}:${job.job_id}:${intent.validation_id}:${job.status}:${job.finished_at ?? ''}`;
    if (record.value.event?.id !== id) {
      record.value.event = {
        id,
        status: job.status,
        validation_id: intent.validation_id,
        observed_at: new Date().toISOString(),
      };
      this.save(record.file, record.value);
    }
    return record.value;
  }

  transition(
    ref: JobRef,
    id: string,
    state: string,
    event?: JobContinuation['event'],
    dispatcher?: string
  ) {
    const current = this.list().find(
      (item) => item.id === id && item.backend === ref.backend && item.job_id === ref.job_id
    );
    if (!current) throw new Error('Unknown continuation');
    const record = this.read(current.directory, current.job_id)!;
    const value = record.value;
    const wfPath = path.join(current.directory, '.mpm-studio', 'workflow.json');
    const workflow = fs.existsSync(wfPath)
      ? JSON.parse(fs.readFileSync(wfPath, 'utf8'))
      : { intentRevision: 0, mode: 'automatic', approvals: {}, pending: null };
    if (state === 'notified') {
      if (!value.notified_at) {
        value.notified_at = new Date().toISOString();
        this.save(record.file, value);
      }
      return { claimed: true, continuation: value };
    }
    if (state === 'check')
      return {
        claimed: value.state === 'running' && value.owner === this.owner && !workflow.pending,
        continuation: value,
      };
    if (state === 'running') {
      if (value.state !== 'waiting' || !event || workflow.pending)
        return { claimed: false, continuation: value };
      value.owner = this.owner;
      value.dispatcher = dispatcher;
      value.event = event;
    } else if (state === 'cancelled') {
      if (!['waiting', 'running'].includes(value.state))
        return { claimed: false, continuation: value };
    } else if (
      !['completed', 'failed', 'interrupted'].includes(state) ||
      value.state !== 'running' ||
      value.owner !== this.owner
    ) {
      return { claimed: false, continuation: value };
    }
    value.state = state as JobContinuation['state'];
    this.save(record.file, value);
    return { claimed: true, continuation: value };
  }
}
