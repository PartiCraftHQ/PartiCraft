import fs from 'node:fs';
import path from 'node:path';
import { createHash, randomUUID } from 'node:crypto';
import type { ConversationWorkspace, ProjectArchiveBinding, ProjectRecord, ProjectRegistry } from './types';
import { isGeometryCapturePath } from './projectFileLinks';

function readJson<T>(filename: string, fallback: T): T {
  if (!fs.existsSync(filename)) return fallback;
  return JSON.parse(fs.readFileSync(filename, 'utf8')) as T;
}

function writeJson(filename: string, value: unknown): void {
  fs.mkdirSync(path.dirname(filename), { recursive: true });
  const temporary = `${filename}.${randomUUID()}.tmp`;
  fs.writeFileSync(temporary, JSON.stringify(value, null, 2), 'utf8');
  try {
    for (let attempt = 0; attempt < 6; attempt++) {
      try {
        fs.renameSync(temporary, filename);
        return;
      } catch (error) {
        const code = (error as { code?: string }).code ?? '';
        if (attempt === 5 || !['EPERM', 'EBUSY', 'EACCES'].includes(code)) throw error;
        try {
          Atomics.wait(new Int32Array(new SharedArrayBuffer(4)), 0, 0, 15 * (attempt + 1));
        } catch {
          // Ignore if SharedArrayBuffer is unavailable in restricted environments.
        }
      }
    }
  } finally {
    fs.rmSync(temporary, { force: true });
  }
}

function key(value: string): string {
  const resolved = path.resolve(value);
  return process.platform === 'win32' ? resolved.toLowerCase() : resolved;
}
const hasControlCharacters = (value: string) =>
  [...value].some((character) => character.charCodeAt(0) < 32);

const PRODUCT_HINT_VERSION = 3;
const PRODUCT_HINTS = '';
const hintDigest = (text: string) =>
  createHash('sha256').update(text.replace(/\r\n/g, '\n').trimEnd()).digest('hex');
// Exact historical product output; substring matching would overwrite user edits.
const LEGACY_PRODUCT_HINT_DIGESTS = new Set([
  'a0e52a81764c68513b1e06dfe3c9a8356d88ca529d9438098503d3880327cbbe',
  '5bbe8c526e2b45685314cff9a7f2a1575765fb14cf0666f3efa949e62d609b27',
]);

function writeProductHints(directory: string): void {
  // Empty product defaults do not create another instruction source.
  if (PRODUCT_HINTS) fs.writeFileSync(path.join(directory, '.tianixhints'), PRODUCT_HINTS, 'utf8');
  writeJson(path.join(directory, '.particraft', 'product-hints.json'), {
    version: PRODUCT_HINT_VERSION,
    file: '.tianixhints',
    sha256: hintDigest(PRODUCT_HINTS),
  });
}

function refreshProductHints(directory: string): void {
  const filename = path.join(directory, '.tianixhints');
  if (!fs.existsSync(filename) || fs.lstatSync(filename).isSymbolicLink()) return;
  const metadataDirectory = path.join(directory, '.particraft');
  if (fs.existsSync(metadataDirectory) && fs.lstatSync(metadataDirectory).isSymbolicLink()) return;
  const text = fs.readFileSync(filename, 'utf8');
  const digest = hintDigest(text);
  if (digest === hintDigest(PRODUCT_HINTS)) return;
  // Only exact known product releases are retired; receipts alone cannot authorize it.
  if (!LEGACY_PRODUCT_HINT_DIGESTS.has(digest)) return;
  const history = path.join(directory, '.particraft', 'instruction-history', `${digest}.txt`);
  if (fs.existsSync(path.dirname(history)) && fs.lstatSync(path.dirname(history)).isSymbolicLink())
    return;
  fs.mkdirSync(path.dirname(history), { recursive: true });
  if (fs.existsSync(history) && fs.readFileSync(history, 'utf8') !== text) return;
  if (!fs.existsSync(history)) fs.writeFileSync(history, text, 'utf8');
  fs.unlinkSync(filename);
  writeProductHints(directory);
}

/** Main-process persistence; browser storage is never the project authority. */
export class ProjectRepository {
  private registryCache: { mtimeMs: number; size: number; value: ProjectRegistry } | null = null;

  constructor(private readonly registryPath: string) {}

  private invalidateCache(): void {
    this.registryCache = null;
  }

  private saveRegistry(registry: ProjectRegistry): void {
    writeJson(this.registryPath, registry);
    this.invalidateCache();
  }

  list(): ProjectRegistry {
    try {
      const stat = fs.statSync(this.registryPath);
      if (
        this.registryCache &&
        this.registryCache.mtimeMs === stat.mtimeMs &&
        this.registryCache.size === stat.size
      ) {
        return {
          ...this.registryCache.value,
          projects: [...this.registryCache.value.projects],
        };
      }
      const parsed = JSON.parse(fs.readFileSync(this.registryPath, 'utf8')) as ProjectRegistry;
      const normalized: ProjectRegistry = {
        ...parsed,
        projects: Array.isArray(parsed?.projects) ? parsed.projects : [],
      };
      this.registryCache = { mtimeMs: stat.mtimeMs, size: stat.size, value: normalized };
      return {
        ...normalized,
        projects: [...normalized.projects],
      };
    } catch {
      this.registryCache = null;
      return { projects: [] };
    }
  }

  open(rootPath: string, name?: string, temporary = false): ProjectRecord {
    if (!path.isAbsolute(rootPath)) throw new Error('请选择完整的项目工作路径');
    fs.mkdirSync(rootPath, { recursive: true });
    const root = fs.realpathSync(rootPath);
    const manifest = path.join(root, '.mpm-studio', 'project.json');
    const existing = readJson<ProjectRecord | null>(manifest, null);
    if (existing && name?.trim() && name.trim() !== existing.name) {
      throw new Error(
        `此文件夹已属于“${existing.name}”，请为新项目选择另一个工作路径，或使用“打开文件夹”继续原项目。`
      );
    }
    const now = new Date().toISOString();
    const record: ProjectRecord = {
      ...(temporary || existing?.temporary ? { temporary: true } : {}),
      id: existing?.id ?? `project-${randomUUID()}`,
      name: existing?.name ?? (name?.trim() || path.basename(root)),
      rootPath: root,
      createdAt: existing?.createdAt ?? now,
      updatedAt: now,
      ...(existing?.archive ? { archive: existing.archive } : {}),
    };
    const registry = this.list();
    const index = registry.projects.findIndex((item) => key(item.rootPath) === key(root));
    if (index < 0) registry.projects.push(record);
    else registry.projects[index] = record;
    if (!record.temporary) registry.activeProjectId = record.id;
    writeJson(manifest, record);
    this.saveRegistry(registry);
    return record;
  }

  mount(record: ProjectRecord, conversations: { seed: string; sessionId?: string }[]): ProjectRecord {
    const registry = this.list();
    const prior = registry.projects.find((item) => item.id === record.id);
    if (prior && fs.existsSync(prior.rootPath))
      throw new Error('同一工程已在另一个位置打开。');
    if (registry.projects.some((item) => key(item.rootPath) === key(record.rootPath)))
      throw new Error('工程工作目录已被使用。');
    fs.mkdirSync(path.join(record.rootPath, 'conversations'), { recursive: true });
    for (const { seed, sessionId } of conversations) {
      const directory = path.join(record.rootPath, 'conversations', `对话-${seed}`);
      for (const folder of ['inputs', 'models', 'scripts', 'runs', 'results', 'reports'])
        fs.mkdirSync(path.join(directory, folder), { recursive: true });
      writeProductHints(directory);
      writeJson(path.join(directory, 'conversation.json'), {
        project: record, path: directory, seed, ...(sessionId ? { sessionId } : {}),
      });
    }
    writeJson(path.join(record.rootPath, '.mpm-studio', 'project.json'), record);
    registry.projects = registry.projects.filter((item) => item.id !== record.id);
    registry.projects.push(record);
    if (!record.temporary) registry.activeProjectId = record.id;
    this.saveRegistry(registry);
    return record;
  }

  bindArchive(root: string, archive: ProjectArchiveBinding): void {
    const registry = this.list();
    const index = registry.projects.findIndex((item) => key(item.rootPath) === key(root));
    if (index < 0) throw new Error('项目不存在。');
    const record = { ...registry.projects[index], archive, updatedAt: new Date().toISOString() };
    registry.projects[index] = record;
    writeJson(path.join(record.rootPath, '.mpm-studio', 'project.json'), record);
    this.saveRegistry(registry);
  }

  rename(rootPath: string, name: string): ProjectRecord {
    const clean = name.trim();
    if (!clean || clean.length > 120 || /[<>:"/\\|?*]/.test(clean) || hasControlCharacters(clean))
      throw new Error('项目名称无效');
    const root = fs.realpathSync(rootPath);
    const manifest = path.join(root, '.mpm-studio', 'project.json');
    const existing = readJson<ProjectRecord | null>(manifest, null);
    if (!existing) throw new Error('项目不存在');
    const record = { ...existing, name: clean, updatedAt: new Date().toISOString() };
    const registry = this.list();
    const index = registry.projects.findIndex((item) => item.id === existing.id);
    if (index < 0) throw new Error('项目不存在');
    registry.projects[index] = record;
    writeJson(manifest, record);
    this.saveRegistry(registry);
    return record;
  }

  remove(rootPath: string, deleteFiles = false): void {
    if (!path.isAbsolute(rootPath)) throw new Error('项目路径无效');
    // A folder moved or deleted outside the app must still leave the list.
    const exists = fs.existsSync(rootPath);
    const root = exists ? fs.realpathSync(rootPath) : path.resolve(rootPath);
    const registry = this.list();
    const removed = registry.projects.filter(
      (item) => key(item.rootPath) === key(root) || key(item.rootPath) === key(rootPath)
    );
    if (removed.length) {
      const ids = new Set(removed.map((item) => item.id));
      registry.projects = registry.projects.filter((item) => !ids.has(item.id));
      if (registry.activeProjectId && ids.has(registry.activeProjectId))
        delete registry.activeProjectId;
      this.saveRegistry(registry);
    }
    if (!deleteFiles || !exists) return;
    try {
      fs.rmSync(root, { recursive: true, force: true, maxRetries: 5, retryDelay: 200 });
    } catch (error) {
      const code = (error as { code?: string }).code;
      if (code === 'EBUSY' || code === 'EPERM' || code === 'ENOTEMPTY')
        throw new Error(
          '项目已从列表移除，但部分文件正被其他程序占用，未能删除。请关闭占用的程序后手动删除文件夹：' +
            root,
          { cause: error }
        );
      throw error;
    }
  }

  export(rootPath: string, destination: string): string {
    const root = fs.realpathSync(rootPath);
    const targetRoot = path.resolve(destination);
    if (key(targetRoot) === key(root) || key(targetRoot).startsWith(`${key(root)}${path.sep}`))
      throw new Error('导出位置不能位于项目文件夹内');
    const target = path.join(targetRoot, path.basename(root));
    fs.mkdirSync(targetRoot, { recursive: true });
    const excludedNames = new Set([
      '.git', '__pycache__', '.cache', '.pytest_cache', 'thumbs.db', 'desktop.ini', '.ds_store', 'workspace.lock',
    ]);
    fs.cpSync(root, target, {
      recursive: true,
      force: true,
      filter: (src) => {
        const base = path.basename(src).toLowerCase();
        if (excludedNames.has(base)) return false;
        if (/^\.(?:precision-cad|cad-asset|import|exchange)-/.test(base)) return false;
        if (base.endsWith('.tmp') || base.endsWith('.lock') || base.endsWith('.pyc')) return false;
        return true;
      },
    });
    return target;
  }

  prepare(rootPath: string, options?: { temporary?: boolean }): ConversationWorkspace {
    const temporary = options?.temporary === true;
    const parent = temporary ? null : this.resolve(rootPath);
    const project = this.open(
      temporary ? path.join(rootPath, '临时对话') : (parent?.project.rootPath ?? rootPath),
      undefined,
      temporary
    );
    const seed = randomUUID();
    const directory = path.join(project.rootPath, 'conversations', `对话-${seed}`);
    for (const folder of ['inputs', 'models', 'scripts', 'runs', 'results', 'reports']) {
      fs.mkdirSync(path.join(directory, folder), { recursive: true });
    }
    const workspace: ConversationWorkspace = { project, path: directory, seed };
    writeJson(path.join(directory, 'conversation.json'), workspace);
    writeProductHints(directory);
    return workspace;
  }

  resolveReadOnly(workingDir: string, registry?: ProjectRegistry): ConversationWorkspace | null {
    const file = path.join(workingDir, 'conversation.json');
    const workspace = readJson<ConversationWorkspace | null>(file, null);
    if (!workspace) return null;
    const project = (registry ?? this.list()).projects.find(
      (item) => item.id === workspace.project.id
    );
    if (!project) return null;
    const conversationsRoot = path.join(project.rootPath, 'conversations');
    let root: string;
    let directory: string;
    try {
      root = fs.realpathSync(conversationsRoot);
      directory = fs.realpathSync(workingDir);
    } catch {
      return null;
    }
    const relative = path.relative(root, directory);
    if (
      !relative ||
      relative.startsWith('..') ||
      path.isAbsolute(relative) ||
      relative.includes(path.sep)
    ) {
      return null;
    }
    return { ...workspace, project, path: directory };
  }

  resolve(workingDir: string): ConversationWorkspace | null {
    const file = path.join(workingDir, 'conversation.json');
    const workspace = readJson<ConversationWorkspace | null>(file, null);
    if (!workspace) return null;
    const project = this.list().projects.find((item) => item.id === workspace.project.id);
    if (!project) return null;
    const root = fs.realpathSync(path.join(project.rootPath, 'conversations'));
    const directory = fs.realpathSync(workingDir);
    const relative = path.relative(root, directory);
    if (
      !relative ||
      relative.startsWith('..') ||
      path.isAbsolute(relative) ||
      relative.includes(path.sep)
    ) {
      throw new Error('对话工作目录不属于当前项目');
    }
    refreshProductHints(directory);
    return { ...workspace, project, path: directory };
  }

  bind(directory: string, sessionId: string): void {
    const workspace = this.resolve(directory);
    if (!workspace) throw new Error('对话工作目录不存在');
    if (workspace.sessionId && workspace.sessionId !== sessionId)
      throw new Error('对话工作目录已被使用');
    writeJson(path.join(directory, 'conversation.json'), { ...workspace, sessionId });
  }

  resolveArtifact(directory: string, sessionId: string, filePath: string): string {
    const workspace = this.resolve(directory);
    if (!workspace || !sessionId || workspace.sessionId !== sessionId)
      throw new Error('文件不属于当前对话');
    if (
      !filePath ||
      hasControlCharacters(filePath) ||
      filePath.replace(/\\/g, '/').startsWith('//')
    )
      throw new Error('文件路径无效');
    const workspaceRoot = fs.realpathSync(workspace.path);
    const target = fs.realpathSync(path.resolve(workspaceRoot, filePath));
    const relative = path.relative(workspaceRoot, target);
    const segments = relative.split(path.sep);
    const capture = isGeometryCapturePath(segments.join('/'));
    const isRootGeneratedFile =
      segments.length === 1 &&
      Boolean(segments[0]) &&
      !segments[0].startsWith('.') &&
      segments[0].toLowerCase() !== 'conversation.json';
    if (
      !relative ||
      path.isAbsolute(relative) ||
      segments.includes('..') ||
      (!capture &&
        !isRootGeneratedFile &&
        !['models', 'inputs', 'scripts', 'runs', 'results', 'reports'].includes(segments[0]))
    )
      throw new Error('只能定位当前对话生成的文件');
    const stat = fs.statSync(target);
    if (!stat.isFile() && (capture || !stat.isDirectory())) throw new Error('文件类型不支持');
    return target;
  }

  readState(directory: string, knownRevision?: string): Record<string, unknown> {
    const workspace = this.resolve(directory);
    if (!workspace) return {};
    const authority = path.join(directory, '.solver-api', 'workspace.json');
    const state = readJson<Record<string, unknown>>(
      fs.existsSync(authority)
        ? authority
        : path.join(directory, '.mpm-studio', 'session-state.json'),
      {}
    );
    if (knownRevision && state.revision === knownRevision) return state;
    // Mesh arrays are fetched asynchronously from the public API. Returning them
    // through synchronous Electron IPC repeatedly stalls all native windows.
    return state;
  }
}
