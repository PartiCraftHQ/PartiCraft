import { afterEach, describe, expect, it } from 'vitest';
import fs from 'node:fs';
import os from 'node:os';
import path from 'node:path';
import { createHash } from 'node:crypto';
import { ProjectRepository } from './projectRepository';
import legacyHints from './__fixtures__/generated-hints-v1.txt?raw';
import currentHints from './__fixtures__/generated-hints-v2.txt?raw';

const roots: string[] = [];
function setup() {
  const root = fs.mkdtempSync(path.join(os.tmpdir(), 'mpm-project-test-'));
  roots.push(root);
  return { root, repository: new ProjectRepository(path.join(root, 'registry.json')) };
}
afterEach(() => {
  for (const root of roots.splice(0)) fs.rmSync(root, { recursive: true, force: true });
});

describe('project disk authority', () => {
  it('binds a mounted project to its archive identity and rehydrates a conversation at its new location', () => {
    const { root, repository } = setup();
    const mounted = path.join(root, '便携工程');
    const archive = { path: path.join(root, '工程.particraft'), revision: 2, sha256: 'a'.repeat(64) };
    const identity = { id: 'project-portable', name: '工程', rootPath: mounted, archive,
      createdAt: '2026-11-18', updatedAt: '2026-11-18' };
    const seed = '25d5cc4c-da72-46be-a85b-96c45b66380d';
    repository.mount(identity, [{ seed, sessionId: 'saved-session' }]);
    const directory = path.join(mounted, 'conversations', `对话-${seed}`);
    expect(repository.resolve(directory)).toMatchObject({ path: directory, project: { id: identity.id },
      sessionId: 'saved-session' });
    expect(repository.open(mounted).archive).toEqual(archive);
    repository.bindArchive(mounted, { ...archive, revision: 3, sha256: 'b'.repeat(64) });
    expect(repository.open(mounted).archive?.revision).toBe(3);
    expect(() => repository.mount({ ...identity, rootPath: path.join(root, 'duplicate') }, []))
      .toThrow();
  });

  it('isolates temporary workspaces under the default directory without selecting a project', () => {
    const { root, repository } = setup();
    const selected = repository.open(path.join(root, 'selected'));
    const defaultRoot = path.join(root, 'default');
    const a = repository.prepare(defaultRoot, { temporary: true });
    const b = repository.prepare(defaultRoot, { temporary: true });
    expect(a.project.rootPath).toBe(path.join(defaultRoot, '临时对话'));
    expect(a.project.temporary).toBe(true);
    expect(a.path).not.toBe(b.path);
    expect(repository.list().activeProjectId).toBe(selected.id);
    expect(fs.existsSync(path.join(selected.rootPath, 'conversations'))).toBe(false);
    repository.bind(a.path, 'temporary-session');
    expect(repository.resolve(a.path)?.sessionId).toBe('temporary-session');
    expect(repository.resolve(b.path)?.sessionId).toBeUndefined();
    repository.open(a.project.rootPath);
    expect(repository.list().activeProjectId).toBe(selected.id);
  });

  it('does not create a redundant product instruction file for new conversations', () => {
    const { root, repository } = setup();
    const workspace = repository.prepare(path.join(root, '项目'));
    expect(fs.existsSync(path.join(workspace.path, '.tianixhints'))).toBe(false);
    const receipt = JSON.parse(
      fs.readFileSync(path.join(workspace.path, '.particraft/product-hints.json'), 'utf8')
    );
    expect(receipt.version).toBe(3);
  });

  it.each([legacyHints, currentHints])(
    'retires exact product templates and preserves original text',
    (fixture) => {
      const { root, repository } = setup();
      const workspace = repository.prepare(path.join(root, '项目'));
      const hintsPath = path.join(workspace.path, '.tianixhints');
      fs.writeFileSync(hintsPath, fixture);
      repository.resolve(workspace.path);
      expect(fs.existsSync(hintsPath)).toBe(false);
      const archive = path.join(workspace.path, '.particraft/instruction-history');
      expect(fs.readdirSync(archive)).toHaveLength(1);
      expect(fs.readFileSync(path.join(archive, fs.readdirSync(archive)[0]), 'utf8')).toBe(fixture);
      repository.resolve(workspace.path);
      expect(fs.readdirSync(archive)).toHaveLength(1);
    }
  );

  it('never replaces user-written instructions or a customized old product template', () => {
    const { root, repository } = setup();
    const workspace = repository.prepare(path.join(root, '项目'));
    const hintsPath = path.join(workspace.path, '.tianixhints');
    const userAgents = path.join(workspace.path, 'AGENTS.md');
    fs.writeFileSync(userAgents, '用户自己的建模要求');
    const fixture = legacyHints;
    for (const text of [
      '用户自己的工作约定',
      `${fixture}\n用户补充：尺寸不可更改`,
      `${currentHints}\n用户补充：保留原色`,
    ]) {
      fs.writeFileSync(hintsPath, text);
      repository.resolve(workspace.path);
      expect(fs.readFileSync(hintsPath, 'utf8')).toBe(text);
      expect(fs.readFileSync(userAgents, 'utf8')).toBe('用户自己的建模要求');
    }
    fs.unlinkSync(hintsPath);
    repository.resolve(workspace.path);
    expect(fs.existsSync(hintsPath)).toBe(false);
  });
  it('preserves custom text even if a receipt claims it was product generated', () => {
    const { root, repository } = setup();
    const workspace = repository.prepare(path.join(root, '项目'));
    const custom = '<!-- particraft:generated-conversation-hints:v2 -->\n我的自定义要求';
    fs.writeFileSync(path.join(workspace.path, '.tianixhints'), custom);
    fs.writeFileSync(
      path.join(workspace.path, '.particraft/product-hints.json'),
      JSON.stringify({
        version: 2,
        file: '.tianixhints',
        sha256: createHash('sha256').update(custom).digest('hex'),
      })
    );
    repository.resolve(workspace.path);
    expect(fs.readFileSync(path.join(workspace.path, '.tianixhints'), 'utf8')).toBe(custom);
  });
  it('reveals only existing assets owned by the requesting conversation', () => {
    const { root, repository } = setup();
    const a = repository.prepare(path.join(root, '项目'));
    const b = repository.prepare(a.project.rootPath);
    repository.bind(a.path, 'a');
    repository.bind(b.path, 'b');
    const report = path.join(a.path, 'reports', '模型参数表.md');
    const otherReport = path.join(b.path, 'reports', '模型参数表.md');
    fs.writeFileSync(report, '参数');
    fs.writeFileSync(otherReport, '其他对话');
    expect(repository.resolveArtifact(a.path, 'a', 'reports/模型参数表.md')).toBe(
      fs.realpathSync(report)
    );
    expect(repository.resolveArtifact(a.path, 'a', report)).toBe(fs.realpathSync(report));
    expect(() => repository.resolveArtifact(a.path, 'b', report)).toThrow();
    expect(() => repository.resolveArtifact(a.path, 'a', otherReport)).toThrow();
    expect(() => repository.resolveArtifact(a.path, 'a', 'conversation.json')).toThrow();
    const capture = '.particraft/geometry/providers/native-4ec90cb5/captures/model.png';
    fs.mkdirSync(path.dirname(path.join(a.path, capture)), { recursive: true });
    fs.writeFileSync(path.join(a.path, capture), 'capture');
    fs.writeFileSync(path.join(a.path, path.dirname(capture), 'state.json'), '{}');
    expect(repository.resolveArtifact(a.path, 'a', capture)).toBe(fs.realpathSync(path.join(a.path, capture)));
    expect(() => repository.resolveArtifact(a.path, 'b', capture)).toThrow();
    expect(() => repository.resolveArtifact(a.path, 'a', path.join(path.dirname(capture), 'state.json'))).toThrow();
    expect(() => repository.resolveArtifact(a.path, 'a', 'reports/missing.md')).toThrow();
    const link = path.join(a.path, 'reports', 'linked');
    fs.symlinkSync(path.dirname(otherReport), link, 'junction');
    expect(() =>
      repository.resolveArtifact(a.path, 'a', path.join(link, '模型参数表.md'))
    ).toThrow();
  });
  it('reads lightweight authority without decoding mesh arrays in the main process', () => {
    const { root, repository } = setup();
    const workspace = repository.prepare(path.join(root, '项目'));
    fs.mkdirSync(path.join(workspace.path, '.solver-api'));
    fs.mkdirSync(path.join(workspace.path, 'models'), { recursive: true });
    const state = path.join(workspace.path, '.solver-api/workspace.json');
    fs.writeFileSync(state, JSON.stringify({ geometry_id: 'a', revision: 'one' }));
    fs.writeFileSync(
      path.join(workspace.path, 'models/manifest.json'),
      JSON.stringify({ geometry_id: 'a', geometry: { mesh_faces: [[0, 1, 2]] } })
    );
    expect(repository.readState(workspace.path)).toEqual({ geometry_id: 'a', revision: 'one' });
    fs.writeFileSync(path.join(workspace.path, 'models/manifest.json'), 'incomplete large mesh');
    expect(repository.readState(workspace.path, 'one').geometry).toBeUndefined();
    fs.writeFileSync(state, JSON.stringify({ geometry_id: 'a', revision: 'two' }));
    expect(repository.readState(workspace.path, 'one')).toEqual({
      geometry_id: 'a',
      revision: 'two',
    });
  });
  it('reopens an existing folder and keeps separate conversation state after restart', () => {
    const { root, repository } = setup();
    const project = repository.open(path.join(root, '山地项目'), '山地');
    const a = repository.prepare(project.rootPath);
    const b = repository.prepare(project.rootPath);
    repository.bind(a.path, 'session-a');
    repository.bind(b.path, 'session-b');
    expect(a.path).not.toBe(b.path);
    fs.mkdirSync(path.join(a.path, '.mpm-studio'));
    fs.writeFileSync(
      path.join(a.path, '.mpm-studio', 'session-state.json'),
      JSON.stringify({ geometry_id: 'a' })
    );
    const reopened = new ProjectRepository(path.join(root, 'registry.json'));
    expect(reopened.open(project.rootPath).id).toBe(project.id);
    expect(reopened.resolve(a.path)?.sessionId).toBe('session-a');
    expect(reopened.readState(a.path)).toEqual({ geometry_id: 'a' });
    expect(reopened.readState(b.path)).toEqual({});
    expect(() => reopened.bind(a.path, 'session-b')).toThrow('已被使用');
    expect(path.dirname(reopened.prepare(a.path).path)).toBe(
      path.join(project.rootPath, 'conversations')
    );
  });
  it('rejects a copied conversation manifest outside its project', () => {
    const { root, repository } = setup();
    const workspace = repository.prepare(path.join(root, '项目'));
    const outside = path.join(root, 'outside');
    fs.mkdirSync(outside);
    fs.copyFileSync(
      path.join(workspace.path, 'conversation.json'),
      path.join(outside, 'conversation.json')
    );
    expect(() => repository.resolve(outside)).toThrow('不属于');
  });

  it('removes a project whose folder was already deleted outside the app', () => {
    const { root, repository } = setup();
    const project = repository.open(path.join(root, '外部删除'), '外部删除');
    fs.rmSync(project.rootPath, { recursive: true, force: true });
    repository.remove(project.rootPath);
    expect(repository.list().projects).toEqual([]);
    expect(repository.list().activeProjectId).toBeUndefined();
  });

  it('treats removing an unregistered folder as already removed', () => {
    const { root, repository } = setup();
    const folder = path.join(root, '未登记');
    fs.mkdirSync(folder);
    expect(() => repository.remove(folder)).not.toThrow();
    expect(fs.existsSync(folder)).toBe(true);
  });

  it('deletes project files only when asked', () => {
    const { root, repository } = setup();
    const kept = repository.open(path.join(root, '保留'), '保留');
    const deleted = repository.open(path.join(root, '删除'), '删除');
    repository.remove(kept.rootPath);
    repository.remove(deleted.rootPath, true);
    expect(fs.existsSync(kept.rootPath)).toBe(true);
    expect(fs.existsSync(deleted.rootPath)).toBe(false);
    expect(repository.list().projects).toEqual([]);
  });
});
