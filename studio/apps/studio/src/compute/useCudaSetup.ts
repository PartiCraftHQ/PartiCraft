import { useEffect, useRef, useState } from 'react';
import type { CudaSetupTask } from './types';

export function useCudaSetup() {
  const compute = window.electron?.compute;
  const getSetup = compute?.getCudaSetup;
  const [task, setTask] = useState<CudaSetupTask | null>(null);
  const [sending, setSending] = useState(false);
  const [actionError, setActionError] = useState(false);
  const revision = useRef(0);

  const active = task?.state === 'running' || task?.state === 'pausing';

  const applySnapshot = (snapshot: CudaSetupTask | null) => {
    setTask((current) =>
      current?.id === snapshot?.id &&
      current?.state === snapshot?.state &&
      current?.phase === snapshot?.phase &&
      current?.downloaded === snapshot?.downloaded &&
      current?.total === snapshot?.total &&
      current?.percent === snapshot?.percent &&
      current?.activeMirror === snapshot?.activeMirror &&
      current?.mirrorUrl === snapshot?.mirrorUrl &&
      current?.result === snapshot?.result
        ? current
        : snapshot
    );
    if (snapshot && snapshot.state !== 'failed') {
      setActionError(false);
    }
  };

  useEffect(() => {
    if (!getSetup) return;
    let disposed = false;
    void (async () => {
      const observed = revision.current;
      try {
        const snapshot = await getSetup();
        if (!disposed && observed === revision.current) {
          applySnapshot(snapshot);
        }
      } catch {
        // The current snapshot remains usable during an IPC reconnect.
      }
    })();
    return () => {
      disposed = true;
    };
  }, [getSetup]);

  useEffect(() => {
    if (!getSetup || !active) return;
    let disposed = false;
    let timer: ReturnType<typeof setTimeout>;
    const poll = async () => {
      const observed = revision.current;
      try {
        const snapshot = await getSetup();
        if (!disposed && observed === revision.current) {
          applySnapshot(snapshot);
        }
      } catch {
        // The current snapshot remains usable during an IPC reconnect.
      } finally {
        if (!disposed) timer = setTimeout(poll, 600);
      }
    };
    timer = setTimeout(poll, 600);
    return () => {
      disposed = true;
      clearTimeout(timer);
    };
  }, [getSetup, active]);

  async function command(action: 'startCudaSetup' | 'pauseCudaSetup') {
    const send = compute?.[action];
    if (!send) return;
    revision.current++;
    setSending(true);
    setActionError(false);
    try {
      applySnapshot(await send());
    } catch {
      setActionError(true);
    } finally {
      revision.current++;
      setSending(false);
    }
  }

  return {
    task,
    sending,
    actionError,
    canStart: Boolean(compute?.startCudaSetup),
    start: () => command('startCudaSetup'),
    pause: () => command('pauseCudaSetup'),
  };
}
