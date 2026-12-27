import { useEffect, useState } from 'react';
import { defineMessages, useIntl } from '../../../i18n';
import type { MessageDescriptor } from 'react-intl';

const i18n = defineMessages({
  detailedLabel: {
    id: 'responseStyle.detailedLabel',
    defaultMessage: 'Detailed',
  },
  detailedDescription: {
    id: 'responseStyle.detailedDescription',
    defaultMessage: 'Tool calls are by default shown open to expose details',
  },
  conciseLabel: {
    id: 'responseStyle.conciseLabel',
    defaultMessage: 'Concise',
  },
  conciseDescription: {
    id: 'responseStyle.conciseDescription',
    defaultMessage: 'Tool calls are by default closed and only show the tool used',
  },
});

export interface ResponseStyle {
  key: string;
  label: MessageDescriptor;
  description: MessageDescriptor;
}

export const all_response_styles: ResponseStyle[] = [
  {
    key: 'detailed',
    label: i18n.detailedLabel,
    description: i18n.detailedDescription,
  },
  {
    key: 'concise',
    label: i18n.conciseLabel,
    description: i18n.conciseDescription,
  },
];

interface ResponseStyleSelectionItemProps {
  currentStyle: string;
  style: ResponseStyle;
  showDescription: boolean;
  handleStyleChange: (newStyle: string) => void;
}

export function ResponseStyleSelectionItem({
  currentStyle,
  style,
  showDescription,
  handleStyleChange,
}: ResponseStyleSelectionItemProps) {
  const intl = useIntl();
  const [checked, setChecked] = useState(currentStyle === style.key);

  useEffect(() => {
    setChecked(currentStyle === style.key);
  }, [currentStyle, style.key]);

  return (
    <div className="group hover:cursor-pointer text-sm">
      <div
        className={`flex items-center justify-between gap-4 text-text-primary py-2.5 px-2.5 ${checked ? 'bg-background-secondary' : 'bg-transparent hover:bg-background-secondary/70'} rounded-lg transition-colors`}
        onClick={() => handleStyleChange(style.key)}
      >
        <div className="flex">
          <div>
            <h3 className="text-sm font-medium text-text-primary">{intl.formatMessage(style.label)}</h3>
            {showDescription && (
              <p className="text-xs text-text-secondary mt-0.5 leading-relaxed">{intl.formatMessage(style.description)}</p>
            )}
          </div>
        </div>

        <div className="relative flex shrink-0 items-center gap-2">
          <input
            type="radio"
            name="responseStyles"
            value={style.key}
            checked={checked}
            onChange={() => handleStyleChange(style.key)}
            className="peer sr-only"
          />
          <div
            className="h-4 w-4 rounded-full border border-border-secondary
                  peer-checked:border-[5px] peer-checked:border-accent
                  peer-checked:bg-surface-raised
                  transition-all duration-150 ease-in-out group-hover:border-border-tertiary"
          ></div>
        </div>
      </div>
    </div>
  );
}
