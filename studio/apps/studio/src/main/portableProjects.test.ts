import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { execFileSync } from 'node:child_process';
import fs from 'node:fs';
import os from 'node:os';
import path from 'node:path';
import type { BrowserWindow } from 'electron';
import { ProjectRepository } from '../projects/projectRepository';
import { hostModule } from './hostModule';
import {
  autoSyncMountedArchive,
  createPortableProject,
  exportPortableConversation,
  flushPendingArchives,
  markArchiveDirty,
  openPortableProject,
  savePortableProject,
} from './portableProjects';

const fixture = vi.hoisted(() => ({
  root: '',
  selected: '',
  python: '',
  repository: null as ProjectRepository | null,
  save: vi.fn(),
}));
vi.mock('electron', () => ({
  app: {
    isPackaged: false,
    getAppPath: () => process.cwd(),
    getPath: () => path.join(fixture.root, 'userData'),
  },
  dialog: {
    showSaveDialog: fixture.save,
    showOpenDialog: async () => ({ filePaths: [fixture.selected] }),
  },
}));
vi.mock('../tianix/bootstrap', () => ({
  get dataRoot() {
    return fixture.root;
  },
  get runtimeRoot() {
    return path.resolve('../../.local/runtime');
  },
  get pythonPath() {
    return fixture.python;
  },
}));
vi.mock('./projects', () => ({ projectRepository: () => fixture.repository }));

const owner = {} as BrowserWindow;
const fromStore = (snippet: string, ...args: string[]) => {
  const source = hostModule('particraft-agent', 'particraft_agent').at(-2)!;
  const script =
    'import sys, json; from pathlib import Path; sys.path.insert(0,sys.argv[1]); ' +
    'from particraft_agent.store import SessionStore; store=SessionStore(Path(sys.argv[2])); ' +
    snippet;
  return execFileSync(
    fixture.python,
    [
      '-I',
      '-B',
      '-X',
      'utf8',
      '-c',
      script,
      source,
      path.join(fixture.root, 'particraft-agent'),
      ...args,
    ],
    { windowsHide: true, encoding: 'utf8' }
  );
};

beforeEach(() => {
  fixture.root = fs.mkdtempSync(path.join(os.tmpdir(), '便携 项目-'));
  fixture.repository = new ProjectRepository(path.join(fixture.root, 'registry.json'));
  fixture.selected = path.join(fixture.root, '导出.pac');
  const embedded = path.resolve('../../.local/runtime/python/python.exe');
  fixture.python = fs.existsSync(embedded) ? embedded : 'python';
  fixture.save.mockReset().mockResolvedValue({ filePath: fixture.selected });
});
afterEach(() => {
  fs.rmSync(fixture.root, { force: true, recursive: true, maxRetries: 4 });
});

function createWorkspace(id: string, temporary = false, root = path.join(fixture.root, '源项目')) {
  const repo = fixture.repository!;
  const entry = repo.prepare(root, { temporary });
  repo.bind(entry.path, id);
  const cad = path.join(entry.path, '.particraft', 'cad');
  fs.mkdirSync(cad, { recursive: true });
  const model = path.join(entry.path, 'models', '实体.step');
  fs.writeFileSync(model, id);
  fs.writeFileSync(path.join(cad, 'workspace-v1.json'), JSON.stringify({ source_path: model }));
  fs.writeFileSync(path.join(cad, '实体.brep'), 'solid');
  fs.writeFileSync(path.join(entry.path, 'runs', 'job.bin'), 'raw');
  fs.writeFileSync(path.join(entry.path, 'results', 'field.bin'), 'result');
  fs.writeFileSync(path.join(entry.path, 'reports', 'plot.svg'), '<svg/>');
  fromStore(
    'store.write(sys.argv[3], 0, json.loads(sys.argv[4]))',
    id,
    JSON.stringify({
      id,
      cwd: entry.path,
      title: '建模',
      created_at: '2026-12-01',
      updated_at: '2026-12-02',
      messages: [{ role: 'user', content: 'mesh' }],
      history: [{ sessionUpdate: 'tool_call_update', toolCallId: 't', rawOutput: { path: model } }],
      metadata: { projectId: entry.project.id },
    })
  );
  return entry;
}

it('creates at the requested path without an overwrite or a second picker, retaining the legacy picker', async () => {
  const target = path.join(fixture.root, '中文 路径', '水槽.pac');
  const mounted = await createPortableProject(owner, '水槽', target);
  expect(mounted?.archive).toMatchObject({ path: target, revision: 1 });
  expect(path.dirname(mounted!.rootPath)).toBe(path.join(fixture.root, 'portable-projects'));
  const original = fs.readFileSync(target);
  await expect(createPortableProject(owner, '水槽', target)).rejects.toThrow('同名工程包已存在');
  await expect(createPortableProject(owner, '水槽', '水槽.pac')).rejects.toThrow('完整');
  expect(fs.readFileSync(target).equals(original)).toBe(true);
  expect(fixture.save).not.toHaveBeenCalled();
  expect((await createPortableProject(owner, '旧入口'))?.archive?.path).toBe(fixture.selected);
  expect(fixture.save).toHaveBeenCalledOnce();
}, 30000);

it.each([false, true])(
  'syncs real CAD, input and chat to a fresh device (over budget = %s)',
  async (large) => {
    const firstRoot = fixture.root;
    const mounted = (await createPortableProject(owner, '水槽', fixture.selected))!;
    const entry = createWorkspace('chat', false, mounted.rootPath);
    fs.writeFileSync(path.join(entry.path, 'inputs', 'case.yaml'), 'input');
    if (large) {
      fs.truncateSync(path.join(entry.path, 'runs', 'job.bin'), 64 * 1024 * 1024);
      fs.truncateSync(path.join(entry.path, 'results', 'field.bin'), 64 * 1024 * 1024 + 1);
    }
    const repo = fixture.repository!;
    await autoSyncMountedArchive(entry.path, async () => false);
    expect(repo.list().projects[0].archive?.revision).toBe(1);
    if (large) await flushPendingArchives();
    else await autoSyncMountedArchive(entry.path);
    expect(repo.list().projects[0].archive?.revision).toBe(2);
    expect(fixture.save).not.toHaveBeenCalled();
    // Copy only the .pac. The receiver has a separate registry, cache and SQLite store.
    const destination = path.join(firstRoot, '第二台 设备');
    fs.mkdirSync(destination);
    const copied = path.join(destination, '收到的工程.pac');
    fs.copyFileSync(fixture.selected, copied);
    fixture.selected = copied;
    fixture.root = destination;
    fixture.repository = new ProjectRepository(path.join(destination, 'registry.json'));
    try {
      const opened = (await openPortableProject(owner))!;
      const cwd = path.join(opened.rootPath, 'conversations', '对话-' + entry.seed);
      expect(opened.resumeSessionId).toBe('chat');
      expect(fs.readFileSync(path.join(cwd, 'models', '实体.step'), 'utf8')).toBe('chat');
      expect(fs.readFileSync(path.join(cwd, 'inputs', 'case.yaml'), 'utf8')).toBe('input');
      expect(fs.existsSync(path.join(cwd, 'runs', 'job.bin'))).toBe(!large);
      expect(fs.existsSync(path.join(cwd, 'results', 'field.bin'))).toBe(!large);
      const record = JSON.parse(fromStore('print(json.dumps(store.read(sys.argv[3])[1]))', 'chat'));
      expect(record.cwd).toBe(cwd);
      expect(record.messages[0].content).toBe('mesh');
      expect(record.history[0].rawOutput.path).toBe(path.join(cwd, 'models', '实体.step'));
    } finally {
      fixture.root = firstRoot;
    }
  },
  30000
);

it('opens a launch path through the archive codec and resumes the most recently updated chat', async () => {
  const firstRoot = fixture.root;
  const mounted = (await createPortableProject(owner, '多对话', fixture.selected))!;
  const entries = [createWorkspace('a', false, mounted.rootPath), createWorkspace('b', false, mounted.rootPath)];
  const newest = entries.sort((a, b) => a.seed.localeCompare(b.seed))[1];
  const id = fixture.repository!.resolve(newest.path)!.sessionId!;
  fromStore(
    'version,record=store.read(sys.argv[3]); record["updated_at"]="2026-12-03"; store.write(sys.argv[3],version,record)',
    id
  );
  await autoSyncMountedArchive(mounted.rootPath);
  const archive = fixture.selected;
  fixture.selected = ''; // No native picker on the command-line path.
  fixture.root = path.join(firstRoot, '接收设备');
  fs.mkdirSync(fixture.root);
  fixture.repository = new ProjectRepository(path.join(fixture.root, 'registry.json'));
  try {
    const opened = (await openPortableProject(owner, false, archive))!;
    expect(opened.resumeSessionId).toBe(id);
    expect((await openPortableProject(owner, false, archive))?.rootPath).toBe(opened.rootPath);
    expect(fixture.repository.list().projects).toHaveLength(1);
    fs.writeFileSync(archive, 'bad archive');
    await expect(openPortableProject(owner, false, archive)).rejects.toThrow();
    expect(fixture.repository.list().projects).toHaveLength(1);
  } finally {
    fixture.root = firstRoot;
  }
}, 30000);

it('saves pending non-chat edits on exit without dropping them while a job is running', async () => {
  const mounted = (await createPortableProject(owner, '水槽', fixture.selected))!;
  markArchiveDirty(mounted);
  fs.writeFileSync(path.join(mounted.rootPath, '模型.step'), 'model');
  await flushPendingArchives(async () => false);
  expect(fixture.repository!.list().projects[0].archive?.revision).toBe(1);
  await flushPendingArchives();
  await flushPendingArchives();
  expect(fixture.repository!.list().projects[0].archive?.revision).toBe(2);
}, 30000);

it('serializes saves, skips unbound folders and refuses external changes', async () => {
  const folder = fixture.repository!.open(path.join(fixture.root, '普通文件夹'));
  const idle = vi.fn(async () => true);
  await autoSyncMountedArchive(folder.rootPath, idle);
  expect(idle).not.toHaveBeenCalled();
  const mounted = (await createPortableProject(owner, '水槽', fixture.selected))!;
  fs.mkdirSync(path.join(mounted.rootPath, 'inputs'));
  fs.writeFileSync(path.join(mounted.rootPath, 'inputs', 'case.yaml'), 'input');
  await Promise.all([
    autoSyncMountedArchive(mounted.rootPath),
    savePortableProject(owner, mounted.rootPath, false),
  ]);
  expect(
    fixture.repository!.list().projects.find((p) => p.id === mounted.id)?.archive?.revision
  ).toBe(3);
  fs.writeFileSync(fixture.selected, 'external change');
  await expect(autoSyncMountedArchive(mounted.rootPath)).rejects.toThrow(/changed/);
  expect(fs.readFileSync(fixture.selected, 'utf8')).toBe('external change');
  expect(fixture.save).not.toHaveBeenCalled();
  fixture.repository!.remove(mounted.rootPath);
  await flushPendingArchives();
}, 30000);

describe.each([true, false])('portable results = %s', (includeResults) => {
  it.each([true, false])(
    'round trips real CAD, public history and result folders (temporary = %s)',
    async (temporary) => {
      const repo = fixture.repository!;
      const first = createWorkspace('source', temporary);
      createWorkspace('other', temporary);
      const previous = repo.list().activeProjectId;
      if (temporary) {
        await exportPortableConversation(owner, first.path, 'source', '建模', includeResults);
        expect(fixture.save).toHaveBeenCalledWith(
          owner,
          expect.objectContaining({ defaultPath: '建模.pac' })
        );
      } else {
        await savePortableProject(owner, first.project.rootPath, true, includeResults);
      }
      const opened = await openPortableProject(owner, temporary);
      expect(opened?.temporary ?? false).toBe(temporary);
      expect(repo.list().activeProjectId).toBe(temporary ? previous : opened!.id);
      expect(opened?.resumeSessionId).toBeTruthy();
      const ids = fs.readdirSync(path.join(opened!.rootPath, 'conversations'));
      expect(ids).toHaveLength(temporary ? 1 : 2);
      const cwd = path.join(opened!.rootPath, 'conversations', '对话-' + first.seed);
      const sessionId = repo.resolve(cwd)!.sessionId!;
      expect(sessionId).not.toBe('source');
      const model = path.join(cwd, 'models', '实体.step');
      const cad = path.join(cwd, '.particraft', 'cad');
      expect(fs.readFileSync(model, 'utf8')).toBe('source');
      expect(fs.readFileSync(path.join(cad, '实体.brep'), 'utf8')).toBe('solid');
      expect(
        JSON.parse(fs.readFileSync(path.join(cad, 'workspace-v1.json'), 'utf8')).source_path
      ).toBe(model);
      expect(fs.existsSync(path.join(cwd, 'reports', 'plot.svg'))).toBe(true);
      expect(fs.existsSync(path.join(cwd, 'runs', 'job.bin'))).toBe(includeResults);
      expect(fs.existsSync(path.join(cwd, 'results', 'field.bin'))).toBe(includeResults);
      const record = JSON.parse(
        fromStore('print(json.dumps(store.read(sys.argv[3])[1]))', sessionId)
      );
      expect(record.cwd).toBe(cwd);
      expect(record.metadata.projectId).toBe(opened!.id);
      expect(record.history[0].rawOutput.path).toBe(model);
      expect(record.messages[0].content).toBe('mesh');
      if (temporary) {
        expect(opened!.resumeSessionId).toBe(sessionId);
        expect((await openPortableProject(owner, true))!.resumeSessionId).not.toBe(sessionId);
      } else {
        await expect(openPortableProject(owner, true)).rejects.toThrow('单个对话');
      }
    },
    30_000
  );
});
