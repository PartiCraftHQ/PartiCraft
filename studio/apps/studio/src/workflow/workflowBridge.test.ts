import fs from 'node:fs';
import os from 'node:os';
import path from 'node:path';
import { request as httpRequest } from 'node:http';
import YAML from 'yaml';
import { afterEach, describe, expect, it } from 'vitest';
import { configureStudioExtensions, startWorkflowBridge } from './workflowBridge';
import { WorkflowStore } from './workflowStore';
import { ProjectRepository } from '../projects/projectRepository';

const roots: string[] = [];
function configure(data: Record<string, unknown>) {
  const root = fs.mkdtempSync(path.join(os.tmpdir(), 'particraft-extensions-'));
  roots.push(root);
  const filename = path.join(root, 'config', 'config.yaml');
  fs.mkdirSync(path.dirname(filename));
  fs.writeFileSync(filename, YAML.stringify(data));
  configureStudioExtensions(root);
  return YAML.parse(fs.readFileSync(filename, 'utf8'));
}
afterEach(() => {
  for (const root of roots.splice(0)) fs.rmSync(root, { recursive: true, force: true });
});

describe('decision publication concurrency', () => {
  it.each(['new request', 'same-ID edit', 'newer question'])(
    'rejects an old request when %s arrives while its HTTP body is in flight',
    async (change) => {
      const root = fs.mkdtempSync(path.join(os.tmpdir(), 'particraft-decision-race-'));
      roots.push(root);
      const repo = new ProjectRepository(path.join(root, 'registry.json'));
      const workspace = repo.prepare(path.join(root, 'project'));
      repo.bind(workspace.path, 'race-session');
      const store = new WorkflowStore(() => repo);
      const expected = store.beginTurn(workspace.path).intentRevision!;
      const options = [
        { label: '继续', description: '当前设置', action: 'continue' as const },
        { label: '修改', description: '先调整', action: 'revise' as const },
      ];
      const bridge = await startWorkflowBridge(store, () => repo);
      try {
        let afterNewTurn: Buffer | undefined;
        const received = new Promise<void>((resolve) =>
          bridge.server.once('request', () => resolve())
        );
        const response = new Promise<{ status: number; state: ReturnType<WorkflowStore['read']> }>(
          (resolve, reject) => {
            const req = httpRequest(
              bridge.env.MPM_STUDIO_BRIDGE_URL + '/request',
              {
                method: 'POST',
                headers: { Authorization: 'Bearer ' + bridge.env.MPM_STUDIO_BRIDGE_TOKEN },
              },
              (res) => {
                const chunks: Buffer[] = [];
                res.on('data', (chunk: Buffer) => chunks.push(chunk));
                res.on('end', () => {
                  try {
                    resolve({
                      status: res.statusCode!,
                      state: JSON.parse(Buffer.concat(chunks).toString('utf8')),
                    });
                  } catch (error) {
                    reject(error);
                  }
                });
                res.on('error', reject);
              }
            );
            req.on('error', reject);
            const body = JSON.stringify({
              directory: workspace.path,
              sessionId: 'race-session',
              stage: 'review',
              subject: 'old-plan',
              title: '旧问题',
              description: '旧描述',
              options,
              force: true,
              expectedIntentRevision: expected,
              userRequest: {
                message_id: 'same-id',
                text: '旧原问',
                context_sha256: 'a'.repeat(64),
              },
            });
            req.write(body.slice(0, 30));
            void received
              .then(() => {
                // A new turn or the dedicated pre-edit invalidation advances
                // the host epoch while the old POST awaits its remaining body.
                const current =
                  change === 'same-ID edit'
                    ? store.invalidateIntent(workspace.path)
                    : store.beginTurn(workspace.path);
                if (change === 'newer question') {
                  store.request(
                    workspace.path,
                    'review',
                    'new-plan',
                    '新问题',
                    '新描述',
                    options,
                    true,
                    undefined,
                    current.intentRevision
                  );
                }
                afterNewTurn = fs.readFileSync(
                  path.join(workspace.path, '.mpm-studio', 'workflow.json')
                );
                req.end(body.slice(30));
              })
              .catch(reject);
          }
        );
        const result = await response;
        expect(result.status).toBe(200);
        expect(result.state.intentRevision).toBe(expected + 1);
        expect(result.state.pending?.title ?? null).toBe(
          change === 'newer question' ? '新问题' : null
        );
        expect(store.read(workspace.path).history).toEqual([]);
        expect(store.read(workspace.path).pending?.subject).not.toBe('old-plan');
        expect(fs.readFileSync(path.join(workspace.path, '.mpm-studio', 'workflow.json'))).toEqual(
          afterNewTurn
        );
      } finally {
        bridge.server.closeAllConnections();
        await new Promise<void>((resolve, reject) =>
          bridge.server.close((error) => (error ? reject(error) : resolve()))
        );
      }
    }
  );
});

describe('additive product extension registration', () => {
  it('enables bounded tool discovery by default and preserves an explicit override', () => {
    expect(configure({}).PARTICRAFT_TOOL_DISCOVERY).toBe(true);
    expect(configure({ PARTICRAFT_TOOL_DISCOVERY: false }).PARTICRAFT_TOOL_DISCOVERY).toBe(false);
  });

  it('preserves enabled and disabled external tools and unrelated settings', () => {
    const extensions = {
      developer: { name: 'developer', type: 'platform', enabled: true },
      cad: { name: 'cad', type: 'stdio', enabled: true, cmd: 'custom-cad', args: ['--api'] },
      disabled: { name: 'disabled', type: 'builtin', enabled: false },
    };
    const result = configure({ extensions, customSetting: { value: 'retained' } });
    for (const [key, value] of Object.entries(extensions))
      expect(result.extensions[key]).toEqual(value);
    expect(result.customSetting).toEqual({ value: 'retained' });
    expect(result.extensions['mpm-solver-api'].enabled).toBe(true);
    expect(result.extensions.computercontroller.enabled).toBe(true);
    expect(result.extensions.computercontroller).not.toHaveProperty('available_tools');
  });

  it('preserves an explicitly disabled document extension and its original tool choices', () => {
    const document = {
      name: 'Computer Controller',
      type: 'builtin',
      enabled: false,
      available_tools: ['xlsx_tool'],
    };
    const result = configure({ extensions: { documents: document } });
    expect(result.extensions.documents).toEqual(document);
    expect(result.extensions).not.toHaveProperty('computercontroller');
  });

  it('refreshes its adapter path while retaining a disabled choice and selected tools', () => {
    const result = configure({
      extensions: {
        'mpm-solver-api': {
          enabled: false,
          cmd: 'obsolete-path',
          available_tools: ['get_results'],
          custom: 'retained',
        },
      },
    });
    const adapter = result.extensions['mpm-solver-api'];
    expect(adapter.enabled).toBe(false);
    expect(adapter.cmd).toBe(process.env.MPM_PYTHON ?? 'python');
    expect(adapter.args).toEqual(['-I', '-m', 'tianix_solver_mcp.studio_mcp']);
    expect(adapter.available_tools).toEqual(['get_results']);
    expect(adapter.custom).toBe('retained');
  });
});
