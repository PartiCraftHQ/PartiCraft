import { useEffect, useState } from 'react';
import type { WorkflowState } from './types';

export function useWorkflow(directory: string | null | undefined) {
  const [state, setState] = useState<WorkflowState | null>(null);
  useEffect(() => {
    setState(null);
    if (!directory || !window.electron?.workflow) return;
    let disposed = false;
    let verified = false;
    let timer: ReturnType<typeof setTimeout>;
    const poll = async () => {
      try {
        if (!verified) {
          const workspace = await window.electron.projects.resolve(directory);
          if (!workspace) {
            disposed = true;
            return;
          }
          verified = true;
        }
        const next = await window.electron.workflow.read(directory);
        if (!disposed)
          setState((current) => (current && current.revision >= next.revision ? current : next));
      } catch {
        /* A new conversation receives a directory when its first message is sent. */
      } finally {
        if (!disposed) timer = setTimeout(poll, 500);
      }
    };
    const onUpdated = (event: Event) => {
      const detail = (event as CustomEvent<{ directory?: string; state?: WorkflowState }>).detail;
      if (!disposed && detail?.directory === directory && detail.state) {
        const next = detail.state;
        setState(current => current && current.revision >= next.revision ? current : next);
      }
    };
    window.addEventListener('particraft:workflow-updated', onUpdated);
    void poll();
    return () => {
      disposed = true;
      clearTimeout(timer);
      window.removeEventListener('particraft:workflow-updated', onUpdated);
    };
  }, [directory]);
  return { state, setState };
}
