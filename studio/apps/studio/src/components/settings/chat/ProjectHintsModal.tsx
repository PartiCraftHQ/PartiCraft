import { useState, useEffect } from 'react';
import { Button } from '../../ui/button';
import { Check } from '../../icons';
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogFooter,
  DialogHeader,
  DialogTitle,
} from '../../ui/dialog';
import { errorMessage } from '../../../utils/conversionUtils';
import { defineMessages, useIntl } from '../../../i18n';

const i18n = defineMessages({
  dialogTitle: {
    id: 'projectHintsModal.dialogTitle',
    defaultMessage: 'Configure the project hints file',
  },
  dialogDescription: {
    id: 'projectHintsModal.dialogDescription',
    defaultMessage:
      'Provide additional context about your project to improve communication with PartiCraft',
  },
  helpText1: {
    id: 'projectHintsModal.helpText1',
    defaultMessage: 'The project hints file stores instructions for this project.',
  },
  helpText2: {
    id: 'projectHintsModal.helpText2',
    defaultMessage: 'Project instructions take effect in subsequent turns.',
  },
  helpText3: {
    id: 'projectHintsModal.helpText3',
    defaultMessage: 'See {link} for more information.',
  },
  helpTextLink: {
    id: 'projectHintsModal.helpTextLink',
    defaultMessage: 'using the project hints file',
  },
  errorReading: {
    id: 'projectHintsModal.errorReading',
    defaultMessage: 'Could not read the project hints file. {error}',
  },
  fileFound: {
    id: 'projectHintsModal.fileFound',
    defaultMessage: 'Project hints file found at {filePath}',
  },
  fileCreating: {
    id: 'projectHintsModal.fileCreating',
    defaultMessage: 'Creating a project hints file at {filePath}',
  },
  placeholder: {
    id: 'projectHintsModal.placeholder',
    defaultMessage: 'Enter project hints here...',
  },
  savedSuccessfully: {
    id: 'projectHintsModal.savedSuccessfully',
    defaultMessage: 'Saved successfully',
  },
  close: {
    id: 'projectHintsModal.close',
    defaultMessage: 'Close',
  },
  saving: {
    id: 'projectHintsModal.saving',
    defaultMessage: 'Saving...',
  },
  save: {
    id: 'projectHintsModal.save',
    defaultMessage: 'Save',
  },
  failedToAccess: {
    id: 'projectHintsModal.failedToAccess',
    defaultMessage: 'Could not access the project hints file',
  },
  failedToSave: {
    id: 'projectHintsModal.failedToSave',
    defaultMessage: 'Could not save the project hints file',
  },
  developer: {
    id: 'projectHintsModal.developer',
    defaultMessage: 'Developer',
  },
});

const HelpText = () => {
  const intl = useIntl();

  return (
    <div className="text-sm flex-col space-y-4 text-text-secondary">
      <p>{intl.formatMessage(i18n.helpText1)}</p>
      <p>{intl.formatMessage(i18n.helpText2)}</p>
    </div>
  );
};

const ErrorDisplay = ({ error }: { error: Error }) => {
  const intl = useIntl();

  return (
    <div className="text-sm text-text-secondary">
      <div className="text-red-600">
        {intl.formatMessage(i18n.errorReading, { error: errorMessage(error) })}
      </div>
    </div>
  );
};

const FileInfo = ({ filePath, found }: { filePath: string; found: boolean }) => {
  const intl = useIntl();

  return (
    <div className="text-sm font-medium mb-2">
      {found ? (
        <div className="text-green-600">
          <Check className="w-4 h-4 inline-block" />{' '}
          {intl.formatMessage(i18n.fileFound, { filePath })}
        </div>
      ) : (
        <div>{intl.formatMessage(i18n.fileCreating, { filePath })}</div>
      )}
    </div>
  );
};

interface ProjectHintsModalProps {
  directory: string;
  setIsProjectHintsModalOpen: (isOpen: boolean) => void;
}

export const ProjectHintsModal = ({
  directory,
  setIsProjectHintsModalOpen,
}: ProjectHintsModalProps) => {
  const intl = useIntl();
  const hintsFilePath = `${directory}/.tianixhints`;
  const [hintsContent, setHintsContent] = useState<string>('');
  const [hintsFileFound, setHintsFileFound] = useState<boolean>(false);
  const [hintsReadError, setHintsReadError] = useState<string>('');
  const [isSaving, setIsSaving] = useState(false);
  const [saveSuccess, setSaveSuccess] = useState(false);

  useEffect(() => {
    const fetchHintsFile = async () => {
      try {
        const { file, error, found } = await window.electron.readProjectHints();
        setHintsContent(file);
        setHintsFileFound(found);
        setHintsReadError(error ?? '');
      } catch (error) {
        console.error('Error fetching .tianixhints file:', error);
        setHintsReadError(intl.formatMessage(i18n.failedToAccess));
      }
    };
    if (directory) void fetchHintsFile();
  }, [directory, intl]);

  const writeFile = async () => {
    setIsSaving(true);
    setSaveSuccess(false);
    try {
      const saved = await window.electron.writeProjectHints(hintsContent);
      if (!saved) {
        throw new Error('Unable to save .tianixhints');
      }
      setSaveSuccess(true);
      setHintsFileFound(true);
      setTimeout(() => setSaveSuccess(false), 3000);
    } catch (error) {
      console.error('Error writing .tianixhints file:', error);
      setHintsReadError(intl.formatMessage(i18n.failedToSave));
    } finally {
      setIsSaving(false);
    }
  };

  return (
    <Dialog open={true} onOpenChange={(open) => setIsProjectHintsModalOpen(open)}>
      <DialogContent className="w-[80vw] max-w-[80vw] sm:max-w-[80vw] max-h-[90vh] flex flex-col">
        <DialogHeader>
          <DialogTitle>{intl.formatMessage(i18n.dialogTitle)}</DialogTitle>
          <DialogDescription>{intl.formatMessage(i18n.dialogDescription)}</DialogDescription>
        </DialogHeader>

        <div className="flex-1 overflow-y-auto space-y-4 pt-2 pb-4">
          <HelpText />

          <div>
            {hintsReadError ? (
              <ErrorDisplay error={new Error(hintsReadError)} />
            ) : (
              <div className="space-y-2">
                <FileInfo filePath={hintsFilePath} found={hintsFileFound} />
                <textarea
                  value={hintsContent}
                  className="w-full h-80 border rounded-md p-2 text-sm resize-none bg-background-primary text-text-primary border-border-primary focus:outline-none focus:ring-2 focus:ring-blue-500"
                  onChange={(event) => setHintsContent(event.target.value)}
                  placeholder={intl.formatMessage(i18n.placeholder)}
                />
              </div>
            )}
          </div>
        </div>

        <DialogFooter>
          {saveSuccess && (
            <span className="text-green-600 text-sm flex items-center gap-1 mr-auto">
              <Check className="w-4 h-4" />
              {intl.formatMessage(i18n.savedSuccessfully)}
            </span>
          )}
          <Button variant="outline" onClick={() => setIsProjectHintsModalOpen(false)}>
            {intl.formatMessage(i18n.close)}
          </Button>
          <Button onClick={writeFile} disabled={isSaving}>
            {isSaving ? intl.formatMessage(i18n.saving) : intl.formatMessage(i18n.save)}
          </Button>
        </DialogFooter>
      </DialogContent>
    </Dialog>
  );
};
