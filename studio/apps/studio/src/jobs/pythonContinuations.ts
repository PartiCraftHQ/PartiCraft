import { execFile } from 'node:child_process';
import { randomUUID } from 'node:crypto';
import { lstat, readFile, readdir, realpath, writeFile, stat } from 'node:fs/promises';
import path from 'node:path';
import { hostModule } from '../main/hostModule';
import { pythonPath } from '../tianix/bootstrap';
import type { PythonEvent, PythonCommand } from './types';

export type PythonContinuationLease = {
  root: string;
  sessionId: string;
  pid: number;
  token?: string;
  frameKey?: string;
};

export type PythonContinuationLeaseResolver = (
  windowId: number,
  command?: PythonCommand
) => PythonContinuationLease | undefined;

export type PythonContinuationOptions = {
  confirmNoPendingTasksForCancel?: (windowId: number, sessionId: string) => boolean;
};

const taskPattern = /^python-[0-9a-f]{32}$/;
async function json(file: string) {
  if (path.relative(file, await realpath(file)) || (await stat(file)).size > 1024 * 1024) throw new Error('Invalid task receipt');
  return JSON.parse(await readFile(file, 'utf8'));
}
async function host(lease: PythonContinuationLease, action: 'claim_python' | 'dispatch_python' | 'revoke_python',
  event: Pick<PythonEvent, 'task' | 'revision'> & { seq?: number }, claimant?: string) {
  const { root, sessionId } = lease;
  return new Promise<string | boolean | undefined>((resolve, reject) => {
    const child = execFile(
      pythonPath,
      [...hostModule('solver-mcp', 'tianix_solver_mcp.project_python'), '--host-tasks'],
      {
        windowsHide: true,
        timeout: 15000,
        encoding: 'utf8',
        env: {
          SystemRoot: process.env.SystemRoot,
          TEMP: process.env.TEMP,
          TMP: process.env.TMP,
          PARTICRAFT_CLAIM_SESSION_ID: sessionId,
        },
      },
      (err, stdout) => {
        if (err) return reject(new Error('Python continuation request failed'));
        try {
          const { ok, claimed, intent, revoked, authorized } = JSON.parse(stdout);
          if (action === 'revoke_python') return resolve(ok === true && revoked === true);
          if (action === 'dispatch_python') return resolve(ok === true && authorized === true);
          resolve(
            ok === true &&
              claimed === true &&
              intent?.session_id === sessionId &&
              intent.op_id === event.task &&
              intent.intent_revision === event.revision &&
              intent.terminal_seq === event.seq &&
              intent.claimed_by === claimant &&
              typeof intent.instruction === 'string'
              ? intent.instruction
              : undefined
          );
        } catch {
          reject(new Error('Invalid claim receipt'));
        }
      }
    );
    child.stdin?.on('error', reject);
    child.stdin?.end(
      JSON.stringify({
        action,
        roots: [root],
        root,
        task_id: event.task,
        intent_revision: event.revision,
        terminal_seq: event.seq,
        claimant,
      })
    );
  });
}

export class PythonContinuations {
  private readonly processId = randomUUID();
  constructor(
    private lease: PythonContinuationLeaseResolver,
    private options?: PythonContinuationOptions
  ) {}
  async request(windowId: number, command: PythonCommand): Promise<PythonEvent | undefined> {
    const lease = this.lease(windowId, command);
    const cancelling = command.action === 'cancel';
    const failure = new Error('Python continuation revocation unconfirmed');
    if (cancelling && (!lease || command.session !== lease.sessionId)) {
      if (
        !lease &&
        typeof command.session === 'string' &&
        command.session.length > 0 &&
        this.options?.confirmNoPendingTasksForCancel?.(windowId, command.session) === true
      ) {
        return undefined;
      }
      throw failure;
    }
    if (!lease) return;
    if (!cancelling && command.session !== undefined && command.session !== lease.sessionId) return;
    const { root, sessionId, pid } = lease;
    const current = () => {
      const next = this.lease(windowId, command);
      if (!next || next.root !== root || next.sessionId !== sessionId || next.pid !== pid) return false;
      return cancelling
        ? next.token === lease.token ||
            (next.frameKey !== undefined && next.frameKey === lease.frameKey)
        : next.token === lease.token;
    };
    const tasks = path.join(root, '.particraft', 'python', 'tasks');
    const claimant = this.processId + '-' + windowId + '-' + pid + '-' + (lease.token ?? '');
    const action = command.action;
    if (
      ![
        'scan',
        'scan_interrupted',
        'claim',
        'dispatch',
        'check',
        'cancel',
        'completed',
        'failed',
        'dismiss',
      ].includes(action)
    )
      return;
    const all = action === 'scan' || action === 'scan_interrupted' || action === 'cancel';
    if (!all && (!command.event || command.event.session !== sessionId)) return;
    const targets: { task: string; revision: number }[] = [];
    let failed = false;
    const normalizePathKey = (targetPath: string) =>
      process.platform === 'win32'
        ? path.resolve(targetPath).toLowerCase()
        : path.resolve(targetPath);
    let names: string[];
    if (all) {
      let hasTasksDir = true;
      names = await readdir(tasks).catch(async (error) => {
        hasTasksDir = false;
        if ((error as NodeJS.ErrnoException).code === 'ENOENT') {
          const canonicalRoot = await realpath(root).catch(() => null);
          if (canonicalRoot) {
            for (const seg of [
              path.join(canonicalRoot, '.particraft'),
              path.join(canonicalRoot, '.particraft', 'python'),
              path.join(canonicalRoot, '.particraft', 'python', 'tasks'),
            ]) {
              const segStat = await lstat(seg).catch((segErr) => {
                if ((segErr as NodeJS.ErrnoException).code === 'ENOENT') return null;
                if (cancelling) throw failure;
                return null;
              });
              if (!segStat) break;
              if (segStat.isSymbolicLink() || !segStat.isDirectory()) {
                if (cancelling) throw failure;
                return [];
              }
            }
          } else if (cancelling) {
            throw failure;
          }
          return [];
        }
        if (cancelling) throw failure;
        return [];
      });
      if (hasTasksDir) {
        const canonicalRoot = await realpath(root).catch(() => null);
        const expectedTasks = canonicalRoot
          ? path.join(canonicalRoot, '.particraft', 'python', 'tasks')
          : null;
        const tasksLstat = await lstat(tasks).catch(() => null);
        const realTasks = await realpath(tasks).catch(() => null);
        if (
          !expectedTasks ||
          !tasksLstat ||
          !tasksLstat.isDirectory() ||
          tasksLstat.isSymbolicLink() ||
          !realTasks ||
          path.relative(normalizePathKey(expectedTasks), normalizePathKey(realTasks)) !== ''
        ) {
          if (cancelling) throw failure;
          return;
        }
      }
    } else {
      names = [command.event!.task];
    }
    for (const task of names) {
      if (typeof task !== 'string' || !taskPattern.test(task)) continue;
      const dir = path.join(tasks, task);
      try {
        if (path.relative(dir, await realpath(dir))) throw failure;
        const intent = await json(path.join(dir, 'follow_up.json'));
        if (
          intent.session_id !== sessionId ||
          intent.op_id !== task ||
          intent.kind !== 'project_python' ||
          !Number.isSafeInteger(intent.intent_revision)
        ) {
          if (cancelling && intent.session_id === sessionId) failed = true;
          continue;
        }
        const revision = intent.intent_revision;
        const marker = path.join(dir, 'desktop-' + revision + '.json');
        if (action === 'cancel') {
          targets.push({ task, revision });
          continue;
        }
        const markerExists = await stat(marker).then(
          () => true,
          () => false
        );
        if (markerExists && action !== 'scan_interrupted' && action !== 'dismiss') {
          continue;
        }
        const receipt = await json(path.join(dir, 'task.json'));
        const { seq, status } = receipt;
        if (
          receipt._session_id !== sessionId ||
          receipt.task_id !== task ||
          !Number.isSafeInteger(seq) ||
          !['completed', 'failed', 'cancelled'].includes(status)
        )
          continue;
        const event: PythonEvent = { task, revision, seq, status, session: sessionId };
        if (!all && (command.event!.revision !== revision || command.event!.seq !== seq)) continue;
        if (!current()) return;
        if (action === 'dismiss') {
          if (markerExists) {
            // Ensure marker is a real file inside task dir before updating to dismissed.
            if (path.relative(marker, await realpath(marker))) throw failure;
          }
          await writeFile(marker, JSON.stringify({ state: 'dismissed', seq }), 'utf8');
          return event;
        }
        if (action === 'scan_interrupted') {
          if (markerExists) {
            const markerData = await json(marker).catch(() => null);
            if (!markerData || markerData.state !== 'failed') continue;
          } else if (
            intent.state !== 'running' ||
            (intent.claimed_by === claimant && !intent.dispatch_committed)
          ) {
            continue;
          }
          return {
            ...event,
            interrupted: true,
            ...(typeof intent.instruction === 'string' && intent.instruction
              ? { instruction: intent.instruction }
              : {}),
          };
        }
        if (action === 'scan' || action === 'claim') {
          if (intent.state !== 'waiting') continue;
          if (action === 'scan') return event;
          const instruction = await host(lease, 'claim_python', event, claimant);
          if (typeof instruction === 'string' && instruction && current()) return { ...event, instruction };
          return;
        }
        if (
          intent.state !== 'running' ||
          intent.claimed_by !== claimant ||
          intent.terminal_seq !== seq
        )
          continue;
        if (action === 'check' || action === 'dispatch') {
          if (intent.dispatch_committed) return;
          if (action === 'check') return event;
          const allowed = await host(lease, 'dispatch_python', event, claimant);
          return allowed === true && current() ? event : undefined;
        }
        await writeFile(marker, JSON.stringify({ state: action, seq }), { flag: 'wx' });
      } catch (error) {
        if (!all) throw error;
        if (cancelling && (error as NodeJS.ErrnoException).code !== 'ENOENT') failed = true;
      }
    }
    if (cancelling) {
      // Freeze all revisions before the first host transaction. Never retry a newer intent.
      for (const target of targets) {
        if (!current()) throw failure;
        if ((await host(lease, 'revoke_python', target).catch(() => false)) !== true) failed = true;
      }
      if (failed || !current()) throw failure;
    }
    return undefined;
  }
}
