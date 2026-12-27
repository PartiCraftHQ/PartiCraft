import { CircleArrowUp, X } from 'lucide-react';
import { useEffect, useState } from 'react';
import { defineMessages, useIntl } from '../../i18n';
import {
  type AppRelease,
  type AppUpdateState,
  formatReleaseTime,
  groupReleaseNotes,
} from '../../utils/appUpdates';
import { formatAppVersionTag } from '../../utils/appVersion';
import { Button } from '../ui/button';
import { HintTooltip } from '../ui/Tooltip';
import { UpdateDialog } from './UpdateStartupDialog';

export const updateMessages = defineMessages({
  availableVersion: {
    id: 'appUpdate.availableVersion',
    defaultMessage: 'Update {version} is ready',
  },
  featureCount: {
    id: 'appUpdate.featureCount',
    defaultMessage: '{count, plural, one {# new feature} other {# new features}}',
  },
  fixCount: {
    id: 'appUpdate.fixCount',
    defaultMessage: '{count, plural, one {# fix} other {# fixes}}',
  },
  view: { id: 'appUpdate.view', defaultMessage: 'View' },
  solver: { id: 'compute.solver', defaultMessage: 'Solver' },
  dismiss: { id: 'appUpdate.dismiss', defaultMessage: 'Hide update card' },
});

export function useAppUpdates() {
  const [state, setState] = useState<AppUpdateState>();
  useEffect(() => {
    const updates = window.electron?.updates;
    if (!updates) return;
    // Don't let a late snapshot overwrite a newer broadcast.
    let acceptSnapshot = true;
    void updates
      .getState()
      .then((snapshot) => {
        if (acceptSnapshot) setState(snapshot);
      })
      .catch(() => {});
    const unsubscribe = updates.subscribe((next) => {
      acceptSnapshot = false;
      setState(next);
    });
    return () => {
      acceptSnapshot = false;
      unsubscribe();
    };
  }, []);
  return state;
}

export function SidebarUpdateNotice({
  release,
  compact,
  onOpen,
  onDismiss,
}: {
  release: AppRelease;
  compact: boolean;
  onOpen: () => void;
  onDismiss: () => void;
}) {
  const intl = useIntl();
  const version = formatAppVersionTag(release.version);
  const title = intl.formatMessage(updateMessages.availableVersion, { version });
  if (compact) {
    return (
      <HintTooltip content={title} side="right">
        <Button
          type="button"
          variant="ghost"
          size="sm"
          shape="round"
          className="no-drag"
          aria-label={title}
          aria-haspopup="dialog"
          onClick={onOpen}
        >
          <CircleArrowUp strokeWidth={1.75} aria-hidden="true" />
        </Button>
      </HintTooltip>
    );
  }

  const { features, fixes, solver } = groupReleaseNotes(release.notes, release.transfer?.layer);
  const summary = [
    features.length && intl.formatMessage(updateMessages.featureCount, { count: features.length }),
    solver.length &&
      `${intl.formatMessage(updateMessages.solver)} (${intl.formatNumber(solver.length)})`,
    fixes.length && intl.formatMessage(updateMessages.fixCount, { count: fixes.length }),
  ]
    .filter(Boolean)
    .join(' · ');

  return (
    <div
      data-testid="sidebar-update-card"
      className="pc-update-card no-drag mx-2.5 mt-2 shrink-0 rounded-xl border border-border-primary bg-background-primary px-3 py-2.5 shadow-xs"
    >
      <div className="flex items-start justify-between gap-1">
        <span className="min-w-0 text-[13px] leading-6 font-semibold text-text-primary tabular-nums [overflow-wrap:anywhere]">
          {title}
        </span>
        <Button
          type="button"
          variant="ghost"
          shape="round"
          size="xs"
          className="-mr-1"
          aria-label={intl.formatMessage(updateMessages.dismiss)}
          onClick={onDismiss}
        >
          <X className="size-3.5" strokeWidth={1.75} aria-hidden="true" />
        </Button>
      </div>
      <div className="mt-1 flex flex-wrap items-center justify-between gap-x-2 gap-y-1.5">
        <span className="min-w-0 flex-[1_1_7.5rem] text-xs text-text-secondary tabular-nums [overflow-wrap:anywhere]">
          {summary || formatReleaseTime(release.publishedAt, intl.locale) || version}
        </span>
        <Button
          type="button"
          size="sm"
          className="ml-auto shrink-0 px-3 text-xs"
          aria-haspopup="dialog"
          onClick={onOpen}
        >
          {intl.formatMessage(updateMessages.view)}
        </Button>
      </div>
    </div>
  );
}

// Keep the settings trigger compatible while sharing the workspace dialog.
export function UpdateNotificationPopover({
  release,
  compact = false,
  open,
  onOpenChange,
}: {
  release: AppRelease;
  compact?: boolean;
  open?: boolean;
  onOpenChange?: (open: boolean) => void;
}) {
  const intl = useIntl();
  const [localOpen, setLocalOpen] = useState(false);
  const setOpen = onOpenChange ?? setLocalOpen;
  const version = formatAppVersionTag(release.version);
  const label = intl.formatMessage(updateMessages.availableVersion, { version });
  return (
    <>
      <Button
        type="button"
        variant="ghost"
        size="sm"
        className="px-2 text-xs tabular-nums"
        aria-label={label}
        aria-haspopup="dialog"
        onClick={() => setOpen(true)}
      >
        {compact ? version : label}
      </Button>
      {(open ?? localOpen) && <UpdateDialog release={release} onClose={() => setOpen(false)} />}
    </>
  );
}
