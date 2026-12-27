import { useEffect, useState } from 'react';
import * as Popover from '@radix-ui/react-popover';
import { Activity, Check, Loader2, Search, Settings2 } from 'lucide-react';
import { Dialog, DialogContent, DialogTitle, DialogDescription } from '../components/ui/dialog';
import { defineMessages, useIntl } from '../i18n';
import type { WorkflowState } from '../workflow/types';
import { DEFAULT_SOLVER, type DiscoveryState, type SolverInstallation } from './types';
import { SolverLaunchSettings } from './SolverLaunchSettings';

const messages = defineMessages({
  solver: { id: 'compute.solver', defaultMessage: 'Solver' },
  mpm: { id: 'compute.mpm', defaultMessage: 'Material point solver' },
  preprocessing: { id: 'compute.preprocessing', defaultMessage: 'Pre/post-processing · no solver' },
  discover: { id: 'compute.discover', defaultMessage: 'Find available solvers on this computer' },
  manage: { id: 'compute.manage', defaultMessage: 'Manage solvers' },
  description: {
    id: 'compute.description',
    defaultMessage:
      'Detect installed solvers and verify license, test execution, and result reading.',
  },
  path: { id: 'compute.path', defaultMessage: 'Optional installation folder or executable path' },
  cancel: { id: 'compute.cancel', defaultMessage: 'Cancel detection' },
  ready: { id: 'compute.ready', defaultMessage: 'Verified' },
  configured: { id: 'compute.configured', defaultMessage: 'Configured' },
  unavailable: { id: 'compute.unavailable', defaultMessage: 'Unavailable' },
  checking: { id: 'compute.checking', defaultMessage: 'Checking' },
  unverified: { id: 'compute.unverified', defaultMessage: 'Not verified' },
  builtIn: { id: 'compute.builtIn', defaultMessage: 'Built in' },
  empty: { id: 'compute.empty', defaultMessage: 'No external solver has been configured.' },
});

export function SolverSelector({
  directory,
  state,
  busy,
  sessionId,
}: {
  directory: string;
  state: WorkflowState | null;
  busy: boolean;
  sessionId?: string | null;
}) {
  const intl = useIntl();
  const [items, setItems] = useState<SolverInstallation[]>([DEFAULT_SOLVER]);
  const [draft, setDraft] = useState(DEFAULT_SOLVER);
  const [open, setOpen] = useState(false);
  const [manage, setManage] = useState(false);
  const [scan, setScan] = useState<DiscoveryState>({ status: 'idle' });
  const [path, setPath] = useState('');
  const [error, setError] = useState('');
  const selected = state?.solver ?? (sessionId ? DEFAULT_SOLVER : draft);
  const label = (item: SolverInstallation) =>
    item.capabilities?.execution_available === false ||
    items.find((candidate) => candidate.id === item.id)?.capabilities?.execution_available === false
      ? intl.formatMessage(messages.preprocessing)
      : item.id === 'mpm'
        ? `${intl.formatMessage(messages.mpm)} ${item.version === 'bundled' ? DEFAULT_SOLVER.version : item.version}`
        : item.label;
  useEffect(() => {
    setDraft(DEFAULT_SOLVER);
    if (!sessionId) void window.electron?.compute?.select(null, 'mpm').catch(() => {});
  }, [sessionId]);
  useEffect(() => {
    if (!window.electron?.compute) return;
    let disposed = false;
    let timer: ReturnType<typeof setTimeout>;
    const load = async () => {
      try {
        const [next, status] = await Promise.all([
          window.electron.compute.installations(),
          window.electron.compute.discovery(),
        ]);
        if (disposed) return;
        setItems(next);
        setScan(status);
        setError('');
      } catch (e) {
        if (!disposed) setError(e instanceof Error ? e.message : String(e));
      }
      if (!disposed && manage) timer = setTimeout(load, 1200);
    };
    void load();
    return () => {
      disposed = true;
      clearTimeout(timer);
    };
  }, [manage, open]);
  const start = async () => {
    setManage(true);
    setOpen(false);
    setError('');
    try {
      setScan(await window.electron.compute.discover(path.trim() ? [path.trim()] : []));
    } catch (e) {
      setError(e instanceof Error ? e.message : String(e));
    }
  };
  return (
    <>
      <Popover.Root open={open} onOpenChange={setOpen}>
        <Popover.Trigger asChild>
          <button
            type="button"
            disabled={busy || !!state?.toolLease}
            aria-label={intl.formatMessage(messages.solver)}
            title={label(selected)}
            className="flex min-w-0 max-w-48 items-center gap-1.5 rounded-md px-1.5 py-1.5 text-xs text-text-secondary transition-colors hover:bg-background-secondary disabled:opacity-50"
          >
            <Activity className="h-3.5 w-3.5 shrink-0" />
            <span className="truncate">{label(selected)}</span>
          </button>
        </Popover.Trigger>
        <Popover.Portal>
          <Popover.Content
            side="top"
            align="start"
            sideOffset={8}
            className="z-50 w-72 max-w-[calc(100vw-2rem)] overflow-hidden rounded-xl border border-border-primary bg-background-primary p-1.5 shadow-lg"
          >
            <div
              className="max-h-64 overflow-y-auto"
              role="listbox"
              aria-label={intl.formatMessage(messages.solver)}
            >
              {items
                .filter(
                  (item) =>
                    item.status === 'ready' ||
                    (item.adapter === 'mpm' && item.status === 'configured')
                )
                .map((item) => (
                  <button
                    key={item.id}
                    type="button"
                    role="option"
                    aria-selected={selected.id === item.id}
                    className="flex w-full items-center gap-2 rounded-lg px-3 py-2.5 text-left text-sm text-text-primary hover:bg-background-secondary"
                    onClick={async () => {
                      try {
                        await window.electron.compute.select(sessionId ? directory : null, item.id);
                        setDraft(item);
                        setOpen(false);
                        setError('');
                      } catch (e) {
                        setError(e instanceof Error ? e.message : String(e));
                      }
                    }}
                  >
                    <span className="min-w-0 flex-1 truncate">{label(item)}</span>
                    {item.id === 'mpm' && (
                      <span className="text-xs text-text-secondary">
                        {intl.formatMessage(messages.builtIn)}
                      </span>
                    )}
                    <Check className={`h-4 w-4 ${selected.id === item.id ? '' : 'invisible'}`} />
                  </button>
                ))}
            </div>
            <div className="my-1 border-t border-border-primary" />
            <button
              type="button"
              onClick={() => void start()}
              className="flex w-full items-center gap-2 rounded-lg px-3 py-2.5 text-left text-xs text-text-secondary hover:bg-background-secondary"
            >
              <Search className="h-4 w-4" />
              {intl.formatMessage(messages.discover)}
            </button>
            <button
              type="button"
              onClick={() => {
                setManage(true);
                setOpen(false);
              }}
              className="flex w-full items-center gap-2 rounded-lg px-3 py-2.5 text-left text-xs text-text-secondary hover:bg-background-secondary"
            >
              <Settings2 className="h-4 w-4" />
              {intl.formatMessage(messages.manage)}
            </button>
            {error && (
              <p role="alert" className="px-3 py-2 text-xs text-red-600">
                {error}
              </p>
            )}
          </Popover.Content>
        </Popover.Portal>
      </Popover.Root>
      <Dialog open={manage} onOpenChange={setManage}>
        <DialogContent className="max-h-[85vh] overflow-y-auto sm:max-w-xl">
          <DialogTitle>{intl.formatMessage(messages.manage)}</DialogTitle>
          <DialogDescription>{intl.formatMessage(messages.description)}</DialogDescription>
          <input
            aria-label={intl.formatMessage(messages.path)}
            placeholder={intl.formatMessage(messages.path)}
            value={path}
            onChange={(e) => setPath(e.target.value)}
            disabled={scan.status === 'running'}
            className="w-full rounded-lg border border-border-primary bg-transparent px-3 py-2 text-sm"
          />
          <div className="flex flex-wrap items-center gap-3">
            <button
              type="button"
              disabled={scan.status === 'running'}
              onClick={() => void start()}
              className="rounded-lg bg-text-primary px-3 py-2 text-sm text-background-primary disabled:opacity-40"
            >
              {intl.formatMessage(messages.discover)}
            </button>
            {scan.status === 'running' && (
              <button
                type="button"
                onClick={() => void window.electron.compute.cancelDiscovery()}
                className="text-sm text-text-secondary"
              >
                {intl.formatMessage(messages.cancel)}
              </button>
            )}
          </div>
          {scan.status !== 'idle' && (
            <p role="status" className="flex items-center gap-2 text-sm text-text-secondary">
              {scan.status === 'running' && <Loader2 className="h-4 w-4 animate-spin" />}
              {scan.message}
            </p>
          )}
          <div className="space-y-2">
            {items
              .filter((i) => i.id !== 'mpm')
              .map((item) => (
                <div key={item.id} className="rounded-xl border border-border-primary p-3">
                  <div className="flex items-center justify-between gap-3">
                    <span className="text-sm font-medium">{item.label}</span>
                    <span
                      className={`text-xs ${item.status === 'ready' ? 'text-emerald-700' : 'text-text-secondary'}`}
                    >
                      {intl.formatMessage(messages[item.status])}
                    </span>
                  </div>
                  {item.message && (
                    <p className="mt-1 text-xs leading-relaxed text-text-secondary">
                      {item.message}
                    </p>
                  )}
                  {item.executable && (
                    <p className="mt-2 break-all text-xs text-text-secondary">{item.executable}</p>
                  )}
                  {item.checked_at && (
                    <time className="mt-1 block text-xs text-text-secondary">
                      {new Date(item.checked_at).toLocaleString()}
                    </time>
                  )}
                  {window.electron?.compute?.configureLaunch && (
                    <SolverLaunchSettings
                      installation={item}
                      disabled={busy || scan.status === 'running'}
                      onSave={async (configuration) => {
                        const update = await window.electron.compute.configureLaunch!(
                          item.id,
                          configuration
                        );
                        setItems((current) =>
                          current.map((entry) => (entry.id === item.id ? update : entry))
                        );
                      }}
                    />
                  )}
                </div>
              ))}
          </div>
          {items.length === 1 && (
            <p className="text-sm text-text-secondary">{intl.formatMessage(messages.empty)}</p>
          )}
          {error && (
            <p role="alert" className="text-sm text-red-600">
              {error}
            </p>
          )}
        </DialogContent>
      </Dialog>
    </>
  );
}
