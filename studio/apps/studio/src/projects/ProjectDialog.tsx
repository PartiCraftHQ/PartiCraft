import { useState } from 'react';
import { Dialog, DialogContent, DialogHeader, DialogTitle } from '../components/ui/dialog';
import { Button } from '../components/ui/button';
import { getInitialWorkingDir } from '../utils/workingDir';
import { useIntl } from '../i18n';
import { projectMessages as messages } from './messages';
import { ensureProject } from './projectStore';
import type { ProjectRecord } from './types';
import { ArchiveOption } from './ArchiveOption';

const DEFAULT_PROJECT_PARENT_KEY = 'particraft.projects.defaultParentDir';

function readDefaultProjectParentDir(): string {
  try {
    const saved = localStorage.getItem(DEFAULT_PROJECT_PARENT_KEY)?.trim();
    if (saved) return saved;
  } catch {
    // Ignore storage read errors
  }
  return getInitialWorkingDir();
}

function projectTarget(baseDir: string, name: string, archive: boolean): string {
  const base = baseDir.trim();
  if (!base || !name) return base;
  const trimmedBase = base.replace(/[\\/]+$/, '');
  const sep = base.includes('\\') || /^[a-zA-Z]:$/.test(trimmedBase) ? '\\' : '/';
  const lastSeg = trimmedBase.split(/[\\/]/).pop() ?? '';
  if (!archive && lastSeg.toLowerCase() === name.toLowerCase()) return trimmedBase;
  return `${trimmedBase}${sep}${name}${archive ? '.pac' : ''}`;
}

export function ProjectDialog({
  onClose,
  onCreated,
}: {
  onClose(): void;
  onCreated(project: ProjectRecord): void;
}) {
  const intl = useIntl();
  const [name, setName] = useState('');
  const [rootPath, setRootPath] = useState(readDefaultProjectParentDir);
  const [useArchiveMode, setUseArchiveMode] = useState(true);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState('');
  const createArchive = window.electron.projects.createArchive;
  const archiveActive = Boolean(createArchive && useArchiveMode);
  const cleanName = archiveActive
    ? name
        .trim()
        .replace(/\.pac$/i, '')
        .trim()
    : name.trim();
  const target = projectTarget(rootPath, cleanName, archiveActive);
  return (
    <Dialog
      open
      onOpenChange={(open) => {
        if (!open && !busy) onClose();
      }}
    >
      <DialogContent className="sm:max-w-md bg-background-primary" aria-describedby={undefined}>
        <DialogHeader>
          <DialogTitle>{intl.formatMessage(messages.create)}</DialogTitle>
        </DialogHeader>
        <form
          className="space-y-4"
          onSubmit={async (event) => {
            event.preventDefault();
            if (busy || !rootPath.trim()) return;
            if (!cleanName || /[<>:"/\\|?*]/.test(cleanName) || /^\.{1,2}$/.test(cleanName)) {
              setError(intl.formatMessage(messages.invalidName));
              return;
            }
            setBusy(true);
            setError('');
            try {
              const project =
                archiveActive && createArchive
                  ? await createArchive(cleanName, target)
                  : await ensureProject(target, cleanName);
              if (!project) return;
              try {
                localStorage.setItem(DEFAULT_PROJECT_PARENT_KEY, rootPath.trim());
              } catch {
                // The project was created even if the preference cannot be saved.
              }
              onCreated(project);
              onClose();
            } catch (err) {
              setError(err instanceof Error ? err.message : String(err));
            } finally {
              setBusy(false);
            }
          }}
        >
          <label className="block space-y-2 text-sm">
            <span>{intl.formatMessage(messages.name)}</span>
            <input
              required
              value={name}
              onChange={(event) => setName(event.target.value)}
              className="w-full rounded-lg border border-border-primary bg-background-primary px-3 py-2"
            />
          </label>
          <label className="block space-y-2 text-sm">
            <span>{intl.formatMessage(messages.path)}</span>
            <div className="flex gap-2">
              <input
                required
                value={rootPath}
                onChange={(event) => setRootPath(event.target.value)}
                className="min-w-0 flex-1 rounded-lg border border-border-primary bg-background-primary px-3 py-2"
              />
              <Button
                type="button"
                variant="outline"
                onClick={async () => {
                  const chosen = await window.electron.directoryChooser();
                  if (!chosen.canceled && chosen.filePaths[0]) {
                    setRootPath(chosen.filePaths[0]);
                  }
                }}
              >
                {intl.formatMessage(messages.browse)}
              </Button>
            </div>
          </label>
          {target && cleanName && (
            <p className="break-all font-mono text-xs text-text-secondary">{target}</p>
          )}
          {createArchive && (
            <ArchiveOption
              label={intl.formatMessage(messages.archiveLabel)}
              hint={intl.formatMessage(messages.archiveHint)}
              checked={useArchiveMode}
              disabled={busy}
              onChange={setUseArchiveMode}
            />
          )}
          {error && (
            <p role="alert" className="text-sm text-red-600">
              {error}
            </p>
          )}
          <div className="flex justify-end gap-2">
            <Button type="button" variant="ghost" onClick={onClose} disabled={busy}>
              {intl.formatMessage(messages.cancel)}
            </Button>
            <Button type="submit" disabled={busy || !rootPath.trim()}>
              {intl.formatMessage(messages.create)}
            </Button>
          </div>
        </form>
      </DialogContent>
    </Dialog>
  );
}
