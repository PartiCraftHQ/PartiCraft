import { execFile } from 'node:child_process';
import { randomUUID } from 'node:crypto';
import { constants } from 'node:fs';
import { DatabaseSync } from 'node:sqlite';
import {
  copyFile, lstat, mkdir, mkdtemp, opendir, readFile, readdir, realpath, rm, utimes, writeFile,
} from 'node:fs/promises';
import path from 'node:path';
import { app, dialog, type BrowserWindow } from 'electron';
import type { ProjectArchiveBinding, ProjectRecord } from '../projects/types';
import { dataRoot, pythonPath, runtimeRoot } from '../tianix/bootstrap';
import { hostModule } from './hostModule';
import { projectRepository } from './projects';

type Descriptor = {
  format: 'particraft.project/1';
  project_id: string;
  name: string;
  revision: number;
};

type ArchiveReport = {
  project: Descriptor;
  archive_sha256: string;
};

type Conversation = { seed: string; sessionId?: string };
const descriptorName = 'particraft-project.json';
const manifestName = 'conversation.json';
const portablePaths = [
  '.mpm-studio/workflow.json',
  '.mpm-studio/session-state.json',
  '.solver-api/workspace.json',
  '.tianix-compute/workspace.json',
] as const;
const dataDirectories = new Set(['assets', 'inputs', 'models', 'scripts', 'runs', 'results',
  'reports', 'cad-imports', 'attachments']);
const extensions = [{ name: 'PartiCraft', extensions: ['pac'] }];
const openExtensions = [{ name: 'PartiCraft', extensions: ['pac', 'particraft'] }];
const rootAsset = /\.(?:step|stp|iges|igs|brep|stl|obj|glb|gltf|dxf|inp|ya?ml|py|csv|svg|png|jpe?g|pdf)$/i;
const uuid = /^[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}$/;
const workspacePath = '$project/';
const fileFields = /(?:paths?|files?|root_?dir|workspace(?:_?dir)?|working_?dir|directory|cwd|output_?dir|manifest|filename)$/i;
let archiveQueue: Promise<void> = Promise.resolve();
const pendingSyncs = new Map<string, symbol>();

async function readJson(file: string): Promise<unknown> {
  return JSON.parse(await readFile(file, 'utf8')) as unknown;
}

function equals(left: string, right: string): boolean {
  return path.relative(path.resolve(left), path.resolve(right)) === '';
}

function contained(root: string, target: string): boolean {
  const relative = path.relative(root, target);
  return !path.isAbsolute(relative) && relative.split(path.sep)[0] !== '..';
}

// Serialize writes, including a manual save made while an automatic save is in flight.
function exclusive<T>(work: () => Promise<T>): Promise<T> {
  const result = archiveQueue.then(work);
  archiveQueue = result.then(() => {}, () => {});
  return result;
}

function run(module: string, ...args: string[]): Promise<unknown> {
  return new Promise((resolve, reject) => {
    const pkg = module.startsWith('particraft_cad.') ? 'cad-runtime' : 'particraft-agent';
    execFile(pythonPath, [...hostModule(pkg, module), ...args], {
      cwd: path.dirname(pythonPath),
      env: {
        CUDA_VISIBLE_DEVICES: '-1',
        SystemRoot: process.env.SystemRoot,
        TEMP: process.env.TEMP,
        TMP: process.env.TMP,
        PARTICRAFT_RUNTIME_ROOT: runtimeRoot,
        OPENBLAS_NUM_THREADS: '1',
        OMP_NUM_THREADS: '1',
        MKL_NUM_THREADS: '1',
        NUMEXPR_NUM_THREADS: '1',
      },
      windowsHide: true,
      maxBuffer: 1024 * 1024,
    }, (error, stdout, stderr) => {
      if (error) {
        reject(new Error(stderr.trim().slice(0, 600) || '工程文件处理进程已中断。'));
        return;
      }
      try {
        resolve(JSON.parse(stdout) as unknown);
      } catch {
        reject(new Error('工程文件处理进程未返回有效回执。'));
      }
    });
  });
}

async function codec(...args: string[]): Promise<ArchiveReport> {
  const reply = await run('particraft_cad.project_archive', ...args) as
    | { ok: true; result: ArchiveReport }
    | { ok: false; error: { code: string; message: string } };
  if (!reply?.ok) throw new Error(reply?.error?.message ?? '工程文件处理失败。');
  return reply.result;
}

function sessionStore(): string {
  return path.join(dataRoot || app.getPath('userData'), 'particraft-agent');
}

function filePath(value: string, opening = false): string {
  const suffix = path.extname(value).toLowerCase();
  if (suffix !== '.pac' && !(opening && suffix === '.particraft'))
    throw new Error('请选择 .pac 文件。');
  return path.resolve(value);
}

async function ownedDirectory(kind: 'mount' | 'save'): Promise<{ root: string; directory: string }> {
  // The shared development data directory itself can be reached through a junction.
  const base = dataRoot || app.getPath('userData');
  await mkdir(base, { recursive: true });
  const root = path.join(await realpath(base), 'portable-projects');
  await mkdir(root, { recursive: true });
  if ((await lstat(root)).isSymbolicLink() || !equals(root, await realpath(root)))
    throw new Error('工程缓存根目录不可用。');
  return { root, directory: await mkdtemp(path.join(root, `${kind}-`)) };
}

async function discard(root: string, directory: string): Promise<void> {
  if (equals(path.dirname(directory), root) && contained(root, directory) && equals(await realpath(directory), directory))
    await rm(directory, { recursive: true, force: true });
}

async function writeMetadata(file: string, value: unknown): Promise<void> {
  await mkdir(path.dirname(file), { recursive: true });
  await writeFile(file, JSON.stringify(value, null, 2), 'utf8');
}

function mapPaths(value: unknown, root: string, restore: boolean, key = ''): unknown {
  if (Array.isArray(value)) return value.map((element) => mapPaths(element, root, restore, key));
  if (value && typeof value === 'object')
    return Object.fromEntries(Object.entries(value)
      .map(([name, entry]) => [name, mapPaths(entry, root, restore, name)]));
  if (typeof value !== 'string' || !fileFields.test(key)) return value;
  if (restore && value.startsWith(workspacePath)) {
    const target = path.resolve(root, value.slice(workspacePath.length));
    if (!contained(root, target)) throw new Error('工程中的资源引用超出工程范围。');
    return target;
  }
  if (!restore && path.isAbsolute(value)) {
    if (!contained(root, value)) throw new Error(`仍有工程外部文件引用（${key}）。`);
    return workspacePath + path.relative(root, value).split(path.sep).join('/');
  }
  return value;
}

async function fileInfo(filename: string) {
  const info = await lstat(filename, { bigint: true }).catch((error: { code?: string }) => {
    if (error.code === 'ENOENT') return null;
    throw error;
  });
  if (info?.isSymbolicLink()) throw new Error('工程数据不能包含符号链接或目录联接。');
  return info;
}

const EXCLUDED_STAGE_NAMES = new Set([
  '.git', '.hg', '.svn', '.env', '.venv', '.local', '.cache', '__pycache__',
  'node_modules', '.pytest_cache', 'credentials', 'credentials.json', 'auth.json',
  '.coverage', '.ds_store', 'thumbs.db', 'workspace.lock', 'desktop.ini',
]);
const EXCLUDED_STAGE_SUFFIXES = [
  '.pyc', '.pyo', '.lock', '.tmp', '.sqlite', '.sqlite3', '.sqlite-wal', '.sqlite-shm',
];

function shouldSkipStagedEntry(name: string): boolean {
  const lower = name.toLowerCase();
  if (EXCLUDED_STAGE_NAMES.has(lower)) return true;
  if (/^\.(?:precision-cad|cad-asset|import|exchange|env\.)/.test(lower)) return true;
  return EXCLUDED_STAGE_SUFFIXES.some((suffix) => lower.endsWith(suffix));
}

async function copyProjectData(source: string, target: string, snapshots: Map<string, bigint[]>, root: string): Promise<void> {
  const before = await fileInfo(source);
  if (!before) throw new Error('工程数据在保存时被移走。');
  if (before.isDirectory()) {
    await mkdir(target, { recursive: true });
    for (const name of await readdir(source)) {
      if (shouldSkipStagedEntry(name)) continue;
      await copyProjectData(path.join(source, name), path.join(target, name), snapshots, root);
    }
  } else if (before.isFile()) {
    if (isManagedMetadata(path.relative(root, source))) {
      await writeMetadata(target, mapPaths(await readJson(source), root, false));
    } else {
      await copyFile(source, target, constants.COPYFILE_EXCL);
    }
    await utimes(target, Number(before.atimeNs) / 1e9, Number(before.mtimeNs) / 1e9);
  } else {
    throw new Error('工程数据包含无法保存的文件类型。');
  }
  snapshots.set(source, [before.dev, before.ino, before.size, before.mtimeNs]);
}

async function verifyStable(snapshots: Map<string, bigint[]>): Promise<void> {
  for (const [file, previous] of snapshots) {
    const info = await fileInfo(file);
    if (!info || [info.dev, info.ino, info.size, info.mtimeNs].some((part, index) => part !== previous[index]))
      throw new Error('工程仍在写入，请等待 Agent 和前处理结束后再保存。');
  }
}

async function conversations(root: string, portable: boolean): Promise<Conversation[]> {
  const directory = path.join(root, 'conversations');
  if (!(await fileInfo(directory))) return [];
  const result: Conversation[] = [];
  for (const name of await readdir(directory)) {
    const seed = name.startsWith('对话-') ? name.slice(3) : '';
    const folder = path.join(directory, name);
    if (!uuid.test(seed) || !(await fileInfo(folder))?.isDirectory())
      throw new Error(`工程含无法识别的对话目录（${name}）。`);
    const file = path.join(folder, manifestName);
    if (!(await fileInfo(file))?.isFile()) throw new Error(`对话缺少清单（${name}）。`);
    const record = await readJson(file) as Partial<Conversation>;
    if (record?.seed !== seed || (record.sessionId !== undefined
        && (typeof record.sessionId !== 'string' || !record.sessionId || record.sessionId.length > 128)))
      throw new Error(`对话清单无效（${name}）。`);
    if (portable && Object.keys(record).some((key) => !['seed', 'sessionId'].includes(key)))
      throw new Error(`对话清单包含本机信息（${name}）。`);
    result.push({ seed, ...(record.sessionId ? { sessionId: record.sessionId } : {}) });
  }
  return result;
}

async function transferMetadata(
  directory: string, destination: string, root: string, snapshots: Map<string, bigint[]>
): Promise<void> {
  for (const relative of portablePaths) {
    const file = path.join(directory, relative);
    const state = await fileInfo(file);
    if (!state) continue;
    if (!state.isFile() || !equals(file, await realpath(file))) throw new Error('工程配置路径无效。');
    await writeMetadata(path.join(destination, relative), mapPaths(await readJson(file), root, false));
    snapshots.set(file, [state.dev, state.ino, state.size, state.mtimeNs]);
  }
}

function isManagedMetadata(relative: string) {
  const name = relative.split(path.sep).join('/');
  return /(?:^|\/)\.particraft\/cad\/(?:.*\/)?(?:workspace-v1|manifest)\.json$/.test(name) ||
    /(?:^|\/)models\/discretization-[\da-f-]+\/(?:manifest|receipt)\.json$/.test(name);
}

async function transferAssets(
  source: string, target: string, root: string, snapshots: Map<string, bigint[]>, includeResults: boolean
) {
  const names = await readdir(source);
  for (const name of names) {
    if (shouldSkipStagedEntry(name)) continue;
    if (!includeResults && ['results', 'runs'].includes(name.toLowerCase())) continue;
    if (!dataDirectories.has(name) && !rootAsset.test(name) && name !== '.particraft') continue;
    const entry = path.join(source, name);
    const info = await fileInfo(entry);
    if (name === '.particraft' && info?.isDirectory()) {
      const cad = path.join(entry, 'cad');
      if ((await fileInfo(cad))?.isDirectory())
        await copyProjectData(cad, path.join(target, name, 'cad'), snapshots, root);
    } else if (dataDirectories.has(name) ? info?.isDirectory() : info?.isFile() && rootAsset.test(name)) {
      await copyProjectData(entry, path.join(target, name), snapshots, root);
    }
  }
}

async function restoreAssets(directory: string, root: string) {
  for (const name of await readdir(directory, { withFileTypes: true })) {
    const file = path.join(directory, name.name);
    if (name.isDirectory()) {
      if (!['runs', 'results'].includes(name.name)) await restoreAssets(file, root);
    } else if (isManagedMetadata(path.relative(root, file))) {
      await writeMetadata(file, mapPaths(await readJson(file), root, true));
    }
  }
}

// Count only the result trees the archive codec can include. Stop before staging
// the first oversized file, even if the aggregate spans several conversations.
async function resultsFitAutoSave(root: string, entries: Conversation[]): Promise<boolean> {
  let remaining = 128n * 1024n * 1024n;
  async function fits(directory: string): Promise<boolean> {
    const info = await fileInfo(directory);
    if (!info) return true;
    if (info.isFile()) {
      remaining -= info.size;
      return remaining >= 0n;
    }
    if (!info.isDirectory()) throw new Error('计算结果文件类型无效。');
    for await (const entry of await opendir(directory)) {
      if (!shouldSkipStagedEntry(entry.name) && !(await fits(path.join(directory, entry.name))))
        return false;
    }
    return true;
  }
  for (const dir of [root, ...entries.map(({ seed }) => path.join(root, 'conversations', `对话-${seed}`))]) {
    if (!(await fits(path.join(dir, 'runs'))) || !(await fits(path.join(dir, 'results')))) return false;
  }
  return true;
}

async function stageProject(
  project: ProjectRecord, stage: string, descriptor: Descriptor, copy: boolean,
  results: boolean | 'auto', selected?: Conversation
) {
  const snapshots = new Map<string, bigint[]>();
  await writeMetadata(path.join(stage, descriptorName), descriptor);
  const entries = selected ? [selected] : await conversations(project.rootPath, false);
  const includeResults = results === 'auto' ? await resultsFitAutoSave(project.rootPath, entries) : results;
  const conversationRoot = path.join(project.rootPath, 'conversations');
  const listing = await fileInfo(conversationRoot);
  if (listing) snapshots.set(conversationRoot, [listing.dev, listing.ino, listing.size, listing.mtimeNs]);
  if (!selected) await transferAssets(project.rootPath, stage, project.rootPath, snapshots, includeResults);
  for (const conversation of entries) {
    const name = `对话-${conversation.seed}`;
    const source = path.join(conversationRoot, name);
    const target = path.join(stage, 'conversations', name);
    const manifest = path.join(source, manifestName);
    const state = await fileInfo(manifest);
    if (!state) throw new Error('项目对话已变更。');
    snapshots.set(manifest, [state.dev, state.ino, state.size, state.mtimeNs]);
    await writeMetadata(path.join(target, manifestName), {
      ...conversation,
      ...(copy && conversation.sessionId ? { sessionId: randomUUID() } : {}),
    });
    await transferMetadata(source, target, project.rootPath, snapshots);
    await transferAssets(source, target, project.rootPath, snapshots, includeResults);
  }
  if (entries.some((entry) => entry.sessionId))
    await run('particraft_agent.project_sessions', 'export', sessionStore(), project.rootPath, stage);
  await verifyStable(snapshots);
  return includeResults;
}

function latestSession(entries: Conversation[]): string | undefined {
  const ids = entries.flatMap(({ sessionId }) => sessionId ? [sessionId] : []);
  if (ids.length < 2) return ids[0];
  // The random conversation folder names have no chronological order.
  const db = new DatabaseSync(path.join(sessionStore(), 'sessions.sqlite3'), { readOnly: true });
  try {
    const row = db.prepare(
      'SELECT id FROM conversations WHERE id IN (SELECT value FROM json_each(?)) ORDER BY updated_at DESC, id LIMIT 1'
    ).get(JSON.stringify(ids));
    return typeof row?.id === 'string' ? row.id : undefined;
  } finally {
    db.close();
  }
}

async function mountArchive(archive: string, temporary = false): Promise<OpenedArchive> {
  const repository = projectRepository();
  const report = await codec('inspect', archive);
  const previous = repository.list().projects.find((entry) => entry.id === report.project.project_id);
  if (!temporary && previous && await fileInfo(previous.rootPath)) {
    if (!previous.archive || !equals(previous.archive.path, archive))
      throw new Error('同一工程已在另一个位置打开。请保存为独立副本。');
    if (previous.archive.sha256 !== report.archive_sha256)
      throw new Error('磁盘上的工程已变更。请先另存当前工作副本。');
    const entries = await conversations(previous.rootPath, false);
    return { ...repository.open(previous.rootPath), resumeSessionId: latestSession(entries) };
  }
  const { root, directory } = await ownedDirectory('mount');
  let keep = false;
  try {
    const extracted = await codec('extract', archive, directory);
    if (extracted.archive_sha256 !== report.archive_sha256)
      throw new Error('工程在打开时发生变更，请重新打开。');
    const entries = await conversations(directory, true);
    const temporaryId = temporary ? randomUUID() : undefined;
    if (temporary && (entries.length !== 1 || !entries[0].sessionId))
      throw new Error('请选择单个对话。');
    const mountedAt = new Date().toISOString();
    const record: ProjectRecord = {
      id: temporary ? `project-${randomUUID()}` : report.project.project_id,
      name: report.project.name, rootPath: directory, createdAt: mountedAt, updatedAt: mountedAt,
      ...(temporary ? { temporary: true } : { archive: binding(archive, report) }),
    };
    if (temporary) await writeMetadata(path.join(directory, descriptorName), { ...report.project, project_id: record.id });
    await restoreAssets(directory, directory);
    for (const conversation of entries) {
      for (const relative of portablePaths) {
        const filename = path.join(directory, 'conversations', `对话-${conversation.seed}`, relative);
        if ((await fileInfo(filename))?.isFile())
          await writeMetadata(filename, mapPaths(await readJson(filename), directory, true));
      }
    }
    if (entries.some((entry) => entry.sessionId)) {
      const restored = await run('particraft_agent.project_sessions', 'import', sessionStore(), directory,
        ...(temporaryId ? ['--temporary-id', temporaryId] : [])) as { count: number };
      if (!restored.count) throw new Error('对话记录缺失。');
      if (temporaryId) entries[0].sessionId = temporaryId;
    }
    // When session restore succeeds, leave the recovered working files available even
    // if writing the local project registry itself fails.
    keep = true;
    repository.mount(record, entries);
    return { ...record, resumeSessionId: latestSession(entries) };
  } finally {
    if (!keep) await discard(root, directory);
  }
}

function binding(archive: string, report: ArchiveReport): ProjectArchiveBinding {
  return { path: archive, sha256: report.archive_sha256, revision: report.project.revision };
}

type OpenedArchive = ProjectRecord & { resumeSessionId?: string };

export function openPortableProject(
  owner: BrowserWindow, temporary = false, launchPath?: string
): Promise<OpenedArchive | null> {
  return exclusive(async () => {
    if (launchPath !== undefined) return mountArchive(filePath(launchPath));
    const picked = await dialog.showOpenDialog(owner, { properties: ['openFile'], filters: openExtensions });
    if (picked.canceled || !picked.filePaths[0]) return null;
    return mountArchive(filePath(picked.filePaths[0], true), temporary);
  });
}

export function createPortableProject(
  owner: BrowserWindow, title: string, targetFilePath?: string
): Promise<ProjectRecord | null> {
  return exclusive(async () => {
    const name = title.trim();
    if (!name || name.length > 120 || /[<>:"/\\|?*]/.test(name)
        || [...name].some((character) => character.charCodeAt(0) < 32))
      throw new Error('项目名称无效。');
    if (targetFilePath === undefined) {
      const picked = await dialog.showSaveDialog(owner, { defaultPath: `${name}.pac`, filters: extensions });
      if (picked.canceled || !picked.filePath) return null;
      targetFilePath = picked.filePath;
    }
    if (!path.isAbsolute(targetFilePath)) throw new Error('请选择完整的项目工作路径。');
    const target = filePath(targetFilePath);
    const parent = path.dirname(target);
    await mkdir(parent, { recursive: true });
    const archive = path.join(await realpath(parent), path.basename(target));
    if (await fileInfo(archive)) throw new Error('同名工程包已存在，请更换项目名称或工作路径。');
    const { root, directory } = await ownedDirectory('save');
    try {
      const descriptor: Descriptor = { format: 'particraft.project/1', project_id: `project-${randomUUID()}`,
        name, revision: 1 };
      await writeMetadata(path.join(directory, descriptorName), descriptor);
      // The codec also rejects concurrent creation under its destination lock.
      await codec('write', directory, archive);
    } finally {
      await discard(root, directory);
    }
    return mountArchive(archive);
  });
}

async function saveProject(
  owner: BrowserWindow | null, workingRoot: string, copy: boolean, results: boolean | 'auto'
): Promise<string | null> {
  if (typeof workingRoot !== 'string' || !path.isAbsolute(workingRoot)) throw new Error('工程路径无效。');
  const repository = projectRepository();
  const project = repository.list().projects.find((entry) => equals(entry.rootPath, workingRoot));
  if (!project || project.temporary) {
    if (!owner) return null;
    throw new Error('请先选择一个保存过名称的工程。');
  }
  const change = pendingSyncs.get(project.rootPath);
  if (!equals(project.rootPath, await realpath(project.rootPath))) throw new Error('工程目录已变更。');
  const previous = !copy && project.archive?.path.toLowerCase().endsWith('.pac') ? project.archive : undefined;
  let archive = previous?.path;
  if (!archive) {
    if (!owner) return null;
    const dialogResult = await dialog.showSaveDialog(owner, {
      defaultPath: path.join(path.dirname(project.rootPath), `${project.name}.pac`), filters: extensions,
    });
    if (dialogResult.canceled || !dialogResult.filePath) return null;
    archive = filePath(dialogResult.filePath);
  }
  if (contained(project.rootPath, archive)) throw new Error('请把工程文件保存到工作目录之外。');
  const { root, directory } = await ownedDirectory('save');
  const descriptor: Descriptor = { format: 'particraft.project/1',
    project_id: copy ? `project-${randomUUID()}` : project.id, name: project.name,
    revision: (previous?.revision ?? 0) + 1 };
  try {
    const includeResults = await stageProject(project, directory, descriptor, copy, results);
    const report = await codec('write', directory, archive,
      ...(includeResults ? [] : ['--without-results']),
      ...(previous ? ['--expected-sha256', previous.sha256] : ['--allow-overwrite']));
    if (!copy) {
      repository.bindArchive(project.rootPath, binding(archive, report));
      // Preparing another workspace or renaming the project can race the codec.
      if (pendingSyncs.get(project.rootPath) === change) pendingSyncs.delete(project.rootPath);
    }
    return archive;
  } finally {
    await discard(root, directory);
  }
}

export function savePortableProject(
  owner: BrowserWindow, workingRoot: string, copy: boolean, includeResults = true
): Promise<string | null> {
  return exclusive(() => saveProject(owner, workingRoot, copy, includeResults));
}

// A prepared workspace can also be populated without a prompt (e.g. a fork).
export function markArchiveDirty(project: ProjectRecord): boolean {
  if (project.temporary || !project.archive?.path.toLowerCase().endsWith('.pac')) return false;
  pendingSyncs.set(project.rootPath, Symbol());
  return true;
}

export function autoSyncMountedArchive(
  workingDirOrRoot: string, idle: () => Promise<boolean> = async () => true
): Promise<void> {
  return exclusive(async () => {
    if (typeof workingDirOrRoot !== 'string' || !path.isAbsolute(workingDirOrRoot)) return;
    const repository = projectRepository();
    const registry = repository.list();
    const project = registry.projects.find((entry) => equals(entry.rootPath, workingDirOrRoot))
      ?? repository.resolveReadOnly(workingDirOrRoot, registry)?.project;
    if (!project || !markArchiveDirty(project)) return;
    if (await idle()) await saveProject(null, project.rootPath, false, 'auto');
  });
}

// Also await any in-flight write when the last window closes.
export function flushPendingArchives(idle?: () => Promise<boolean>): Promise<void> {
  return exclusive(async () => {
    const failures: unknown[] = [];
    for (const root of pendingSyncs.keys()) {
      if (idle && !(await idle())) break;
      try {
        if (!(await saveProject(null, root, false, 'auto'))) pendingSyncs.delete(root);
      } catch (error) {
        // A conflict on one drive must not prevent other projects from being saved.
        failures.push(error);
      }
    }
    if (failures.length) throw new AggregateError(failures, failures.map(String).join('\n'));
  });
}

export function exportPortableConversation(
  owner: BrowserWindow, workingDir: string, sessionId: string, title: string, includeResults = true
): Promise<string | null> {
  return exclusive(async () => {
    if (typeof workingDir !== 'string' || !path.isAbsolute(workingDir) ||
        typeof sessionId !== 'string' || !sessionId || typeof title !== 'string')
      throw new Error('对话无效。');
    const workspace = projectRepository().resolveReadOnly(workingDir);
    if (!workspace || workspace.sessionId !== sessionId || !uuid.test(workspace.seed) ||
        !equals(workingDir, path.join(workspace.project.rootPath, 'conversations', `对话-${workspace.seed}`)) ||
        !equals(workingDir, await realpath(workingDir))) throw new Error('对话目录无效。');
    const name = title.replace(/[<>:"/\\|?*]/g, '_').replace(/\s+/g, ' ').trim().slice(0, 120) || 'PartiCraft';
    const picked = await dialog.showSaveDialog(owner, { defaultPath: `${name}.pac`, filters: extensions });
    if (picked.canceled || !picked.filePath) return null;
    const archive = filePath(picked.filePath);
    if (contained(workspace.project.rootPath, archive)) throw new Error('请选择工作目录外的位置。');
    const { root, directory } = await ownedDirectory('save');
    try {
      await stageProject(workspace.project, directory, {
        format: 'particraft.project/1', project_id: `project-${randomUUID()}`, name, revision: 1,
      }, true, includeResults, { seed: workspace.seed, sessionId });
      await codec('write', directory, archive, '--allow-overwrite', ...(includeResults ? [] : ['--without-results']));
      return archive;
    } finally {
      await discard(root, directory);
    }
  });
}
