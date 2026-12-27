import { Lock } from 'lucide-react';
import { useEffect, useState } from 'react';
import { acpReadConfig } from '../../../../../acp/config';
import { defineMessages, useIntl } from '../../../../../i18n';

const i18n = defineMessages({
  defaultMessage: {
    id: 'secureStorageNotice.defaultMessage',
    defaultMessage: 'Keys will be stored securely in the offline system keychain',
  },
  fileStorage: {
    id: 'secureStorageNotice.fileStorage',
    defaultMessage: 'Keys will be stored in this app’s local configuration',
  },
});

export function SecureStorageNotice() {
  const intl = useIntl();
  const [localFileStorage, setLocalFileStorage] = useState(
    () => window.appConfig?.get('PARTICRAFT_FILE_SECRET_STORAGE') === true
  );
  useEffect(() => {
    if (window.appConfig?.get('PARTICRAFT_FILE_SECRET_STORAGE') === true) return;
    let active = true;
    void acpReadConfig('PARTICRAFT_DISABLE_KEYRING')
      .then((value) => {
        if (active && (value === true || value === 'true' || value === '1')) {
          setLocalFileStorage(true);
        }
      })
      .catch(() => {});
    return () => {
      active = false;
    };
  }, []);
  const displayMessage = intl.formatMessage(
    localFileStorage ? i18n.fileStorage : i18n.defaultMessage
  );
  return (
    <div className="flex items-center gap-2 text-text-secondary">
      <Lock aria-hidden="true" className="size-4 shrink-0" />
      <span>{displayMessage}</span>
    </div>
  );
}
