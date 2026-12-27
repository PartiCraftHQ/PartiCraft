import { fetchLoopback } from '../proxy';
import type { ProjectRepository } from './projectRepository';

// This adapter uses only the public HTTP API. Geometry parsing and execution
// remain in the standalone service, which can also be used without Electron.
export class ProjectStateBridge {
  private pending = new Map<string, Promise<Record<string, unknown>>>();
  constructor(
    private readonly baseURL: string,
    private readonly apiKey: string
  ) {}

  read(
    repository: ProjectRepository,
    directory: string,
    knownRevision?: string
  ): Promise<Record<string, unknown>> {
    const key = `${directory}\0${knownRevision ?? ''}`;
    const existing = this.pending.get(key);
    if (existing) return existing;
    const request = this.sync(repository, directory, knownRevision).finally(() =>
      this.pending.delete(key)
    );
    this.pending.set(key, request);
    return request;
  }

  private async sync(
    repository: ProjectRepository,
    directory: string,
    knownRevision?: string
  ): Promise<Record<string, unknown>> {
    const workspace = repository.resolve(directory);
    if (!workspace) return {};
    try {
      const headers = {
        'Content-Type': 'application/json',
        Authorization: `Bearer ${this.apiKey}`,
      };
      const registered = await fetchLoopback(`${this.baseURL}/v1/workspaces`, {
        method: 'POST',
        headers,
        body: JSON.stringify({ path: workspace.path }),
        signal: AbortSignal.timeout(2000),
      });
      if (!registered.ok) throw new Error('工作目录注册失败');
      const record = (await registered.json()) as { workspace_id: string };
      const state = await fetchLoopback(
        `${this.baseURL}/v1/workspaces/${encodeURIComponent(record.workspace_id)}/state`,
        {
          headers,
          signal: AbortSignal.timeout(3000),
        }
      );
      if (!state.ok) throw new Error('模型文件同步失败');
    } catch {
      // Cached geometry stays available when the local service is restarting.
      // The next poll retries automatically, without blocking the composer.
    }
    return repository.readState(workspace.path, knownRevision);
  }
}
