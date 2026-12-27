import type { AgentServeExitSignal, AgentServeResult, Logger } from './agentServe';

export const AGENT_SERVE_EXITED_USER_MESSAGE =
  "This window's PartiCraft backend stopped. Close this window and open a new chat to start a new backend. If this keeps happening, restart PartiCraft.";

export interface AgentServeLease {
  acpUrl: string;
  secretKey: string;
  cleanup: () => Promise<void>;
  windowIds: Set<number>;
  cleanedUp: boolean;
  exited: boolean;
  exitCode: number | null;
  exitSignal: AgentServeExitSignal;
}

export interface AgentTaskOwner {
  pid: number;
  workingDir: string;
}

export class AgentServeLeaseRegistry {
  private leasesByWindowId = new Map<number, AgentServeLease>();
  private retainedLeases = new Set<AgentServeLease>();
  private cleanups = new WeakMap<AgentServeLease, Promise<void>>();
  private taskOwnerByLease = new WeakMap<
    AgentServeLease,
    {
      owner: AgentTaskOwner;
      hasExited: () => boolean;
    }
  >();

  constructor(private readonly logger: Logger) {}

  create(result: AgentServeResult, secretKey: string): AgentServeLease {
    const lease: AgentServeLease = {
      acpUrl: result.acpUrl,
      secretKey,
      cleanup: result.cleanup,
      windowIds: new Set<number>(),
      cleanedUp: false,
      exited: false,
      exitCode: null,
      exitSignal: null,
    };
    const pid = result.process.pid;
    this.retainedLeases.add(lease);
    if (Number.isSafeInteger(pid) && pid! > 0 && result.workingDir) {
      this.taskOwnerByLease.set(lease, {
        owner: { pid: pid!, workingDir: result.workingDir },
        hasExited: result.hasExited,
      });
    }

    const markExited = ({
      code,
      signal,
      logUnexpected,
    }: {
      code?: number | null;
      signal?: AgentServeExitSignal;
      logUnexpected: boolean;
    }) => {
      const firstExit = !lease.exited;
      lease.exited = true;
      if (code !== undefined) {
        lease.exitCode = code;
      }
      if (signal !== undefined) {
        lease.exitSignal = signal;
      }

      if (logUnexpected && firstExit && !lease.cleanedUp) {
        this.logger.error('PartiCraft ACP server exited unexpectedly', {
          code: lease.exitCode,
          signal: lease.exitSignal,
          windowIds: [...lease.windowIds],
        });
      }
    };

    result.process.once('exit', (code, signal) => {
      markExited({ code, signal, logUnexpected: true });
    });

    if (result.hasExited()) {
      const exitDetails = result.getExitDetails();
      markExited({ code: exitDetails.code, signal: exitDetails.signal, logUnexpected: false });
    }

    return lease;
  }

  createExternal(
    acpUrl: string,
    secretKey: string,
    cleanup: () => Promise<void> = async () => undefined
  ): AgentServeLease {
    const lease: AgentServeLease = {
      acpUrl,
      secretKey,
      cleanup,
      windowIds: new Set<number>(),
      cleanedUp: false,
      exited: false,
      exitCode: null,
      exitSignal: null,
    };
    this.retainedLeases.add(lease);
    return lease;
  }

  get(windowId: number): AgentServeLease | null {
    return this.leasesByWindowId.get(windowId) ?? null;
  }

  hasLocalBackend(windowId: number): boolean {
    const lease = this.get(windowId);
    return !!lease && this.taskOwnerByLease.has(lease);
  }

  getAcpUrl(windowId: number): string | null {
    const lease = this.get(windowId);
    if (!lease) {
      return null;
    }
    if (lease.exited) {
      throw new Error(AGENT_SERVE_EXITED_USER_MESSAGE);
    }
    return lease.acpUrl;
  }

  getSecretKey(windowId: number): string | null {
    const lease = this.get(windowId);
    if (!lease) {
      return null;
    }
    if (lease.exited) {
      throw new Error(AGENT_SERVE_EXITED_USER_MESSAGE);
    }
    return lease.secretKey;
  }

  attachWindow(windowId: number, lease: AgentServeLease) {
    lease.windowIds.add(windowId);
    this.leasesByWindowId.set(windowId, lease);
  }

  async releaseWindow(windowId: number) {
    const lease = this.leasesByWindowId.get(windowId);
    this.leasesByWindowId.delete(windowId);

    if (!lease) {
      return;
    }

    lease.windowIds.delete(windowId);
    if (lease.windowIds.size === 0) {
      await this.cleanupLease(lease);
    }
  }

  async cleanupLease(lease: AgentServeLease) {
    const pending = this.cleanups.get(lease);
    if (pending) return pending;
    if (lease.cleanedUp) {
      return;
    }
    lease.cleanedUp = true;
    const cleanup = Promise.resolve()
      .then(() => lease.cleanup())
      .then(() => {
        for (const windowId of lease.windowIds) {
          if (this.leasesByWindowId.get(windowId) === lease) this.leasesByWindowId.delete(windowId);
        }
        lease.windowIds.clear();
        this.retainedLeases.delete(lease);
      })
      .catch((error) => {
        lease.cleanedUp = false;
        this.logger.error('Failed to cleanup agent serve backend:', error);
        throw error;
      })
      .finally(() => this.cleanups.delete(lease));
    this.cleanups.set(lease, cleanup);
    return cleanup;
  }

  activeLeaseCount(): number {
    return this.uniqueLeases().length;
  }

  /** Only Agent processes this desktop will release for this close action. */
  // Unlike shutdown ownership, a continuation lease need not be the last window.
  continuationOwner(windowId: number): AgentTaskOwner | undefined {
    const lease = this.get(windowId);
    if (!lease?.windowIds.has(windowId) || lease.cleanedUp || lease.exited) return;
    const data = this.taskOwnerByLease.get(lease);
    if (!data || data.hasExited()) return;
    return { ...data.owner };
  }

  taskOwners = (windowId?: number): AgentTaskOwner[] => {
    const selected = windowId === undefined ? this.uniqueLeases() : [this.get(windowId)];
    const owners: AgentTaskOwner[] = [];
    const seen = new Set<number>();
    for (const lease of selected) {
      if (!lease || lease.cleanedUp || lease.exited) continue;
      if (windowId !== undefined && (lease.windowIds.size !== 1 || !lease.windowIds.has(windowId)))
        continue;
      const data = this.taskOwnerByLease.get(lease);
      if (!data || data.hasExited() || seen.has(data.owner.pid)) continue;
      seen.add(data.owner.pid);
      owners.push({ ...data.owner });
    }
    return owners;
  };

  async cleanupAll() {
    await Promise.all(this.uniqueLeases().map((lease) => this.cleanupLease(lease)));
  }

  private uniqueLeases(): AgentServeLease[] {
    return [...new Set([...this.retainedLeases, ...this.leasesByWindowId.values()])];
  }
}
