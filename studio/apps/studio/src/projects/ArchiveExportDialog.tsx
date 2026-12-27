import { useState } from 'react';
import { toast } from 'react-toastify';
import { Button } from '../components/ui/button';
import {
  Dialog,
  DialogContent,
  DialogFooter,
  DialogHeader,
  DialogTitle,
} from '../components/ui/dialog';
import { useIntl } from '../i18n';
import { projectMessages } from './messages';
import { ArchiveOption } from './ArchiveOption';

export function ArchiveExportDialog({
  onExport,
  onClose,
}: {
  onExport: (includeResults: boolean) => Promise<string | null>;
  onClose: () => void;
}) {
  const intl = useIntl();
  const [includeResults, setIncludeResults] = useState(false);
  const [busy, setBusy] = useState(false);
  const submit = async () => {
    if (busy) return;
    setBusy(true);
    try {
      const saved = await onExport(includeResults);
      if (saved) toast.success(saved);
      onClose();
    } catch (error) {
      toast.error(String(error));
      setBusy(false);
    }
  };
  return (
    <Dialog
      open
      onOpenChange={(open) => {
        if (!open && !busy) onClose();
      }}
    >
      <DialogContent className="sm:max-w-sm" aria-describedby={undefined}>
        <DialogHeader>
          <DialogTitle>{intl.formatMessage(projectMessages.export)} .pac</DialogTitle>
        </DialogHeader>
        <ArchiveOption
          label={intl.formatMessage(projectMessages.includeResults)}
          hint={intl.formatMessage(projectMessages.resultsHint)}
          checked={includeResults}
          disabled={busy}
          onChange={setIncludeResults}
        />
        <DialogFooter>
          <Button variant="secondary" disabled={busy} onClick={onClose}>
            {intl.formatMessage(projectMessages.cancel)}
          </Button>
          <Button disabled={busy} onClick={() => void submit()}>
            {intl.formatMessage(projectMessages.export)}
          </Button>
        </DialogFooter>
      </DialogContent>
    </Dialog>
  );
}
