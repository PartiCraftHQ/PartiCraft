import { useState, useEffect } from 'react';
import { Switch } from '../../ui/switch';
import { defineMessages, useIntl } from '../../../i18n';

const i18n = defineMessages({
  title: {
    id: 'spellcheckToggle.title',
    defaultMessage: 'Enable Spellcheck',
  },
  description: {
    id: 'spellcheckToggle.description',
    defaultMessage: 'Check spelling in the chat input. Requires restart to take effect.',
  },
});

export const SpellcheckToggle = () => {
  const intl = useIntl();
  const [enabled, setEnabled] = useState(true);

  useEffect(() => {
    const loadState = async () => {
      if (typeof window.electron?.getSpellcheckState !== 'function') return;
      const state = await window.electron.getSpellcheckState();
      setEnabled(state);
    };
    void loadState();
  }, []);

  const handleToggle = async (checked: boolean) => {
    setEnabled(checked);
    await window.electron.setSpellcheck(checked);
  };

  return (
    <div className="flex items-center justify-between gap-4 py-3 px-2 hover:bg-background-secondary/70 rounded-lg transition-colors">
      <div>
        <h3 className="text-sm font-medium text-text-primary">{intl.formatMessage(i18n.title)}</h3>
        <p className="text-xs text-text-secondary max-w-md mt-0.5 leading-relaxed">
          {intl.formatMessage(i18n.description)}
        </p>
      </div>
      <div className="flex shrink-0 items-center">
        <Switch checked={enabled} onCheckedChange={handleToggle} variant="mono" />
      </div>
    </div>
  );
};
