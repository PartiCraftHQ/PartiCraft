import { useId, forwardRef } from 'react';
import { defineMessages, useIntl } from '../../../i18n';

const i18n = defineMessages({
  autonomousLabel: {
    id: 'modeSelectionItem.autonomousLabel',
    defaultMessage: 'Autonomous',
  },
  autonomousDescription: {
    id: 'modeSelectionItem.autonomousDescription',
    defaultMessage: 'Full file modification capabilities, edit, create, and delete files freely.',
  },
  manualLabel: {
    id: 'modeSelectionItem.manualLabel',
    defaultMessage: 'Manual',
  },
  manualDescription: {
    id: 'modeSelectionItem.manualDescription',
    defaultMessage: 'All tools, extensions and file modifications will require human approval',
  },
  smartLabel: {
    id: 'modeSelectionItem.smartLabel',
    defaultMessage: 'Smart',
  },
  smartDescription: {
    id: 'modeSelectionItem.smartDescription',
    defaultMessage: 'Intelligently determine which actions need approval based on risk level',
  },
  chatOnlyLabel: {
    id: 'modeSelectionItem.chatOnlyLabel',
    defaultMessage: 'Chat only',
  },
  chatOnlyDescription: {
    id: 'modeSelectionItem.chatOnlyDescription',
    defaultMessage: 'Engage with the selected provider without using tools or extensions.',
  },
});

export interface AgentMode {
  key: string;
  labelDescriptor: { id: string; defaultMessage: string };
  descriptionDescriptor: { id: string; defaultMessage: string };
}

export const allAgentModes: AgentMode[] = [
  {
    key: 'auto',
    labelDescriptor: i18n.autonomousLabel,
    descriptionDescriptor: i18n.autonomousDescription,
  },
  {
    key: 'approve',
    labelDescriptor: i18n.manualLabel,
    descriptionDescriptor: i18n.manualDescription,
  },
  {
    key: 'smart_approve',
    labelDescriptor: i18n.smartLabel,
    descriptionDescriptor: i18n.smartDescription,
  },
  {
    key: 'chat',
    labelDescriptor: i18n.chatOnlyLabel,
    descriptionDescriptor: i18n.chatOnlyDescription,
  },
];

interface ModeSelectionItemProps {
  currentMode: string;
  mode: AgentMode;
  showDescription: boolean;
  handleModeChange: (newMode: string) => void;
}

export const ModeSelectionItem = forwardRef<HTMLDivElement, ModeSelectionItemProps>(
  ({ currentMode, mode, showDescription, handleModeChange }, ref) => {
    const intl = useIntl();
    const id = useId();
    const checked = currentMode === mode.key;

    return (
      <div ref={ref} className="group hover:cursor-pointer text-sm">
        <label
          className={`flex items-center justify-between gap-4 text-text-primary py-2.5 px-2.5 ${checked ? 'bg-background-secondary' : 'bg-transparent hover:bg-background-secondary/70'} rounded-lg transition-colors`}
        >
          <span className="flex">
            <span>
              <span
                id={id}
                role="heading"
                aria-level={3}
                className="block text-sm font-medium text-text-primary"
              >
                {intl.formatMessage(mode.labelDescriptor)}
              </span>
              {showDescription && (
                <span
                  id={id + '-description'}
                  className="block text-xs text-text-secondary mt-0.5 leading-relaxed"
                >
                  {intl.formatMessage(mode.descriptionDescriptor)}
                </span>
              )}
            </span>
          </span>

          <span className="relative flex shrink-0 items-center gap-2">
            <input
              type="radio"
              name="modes"
              aria-labelledby={id}
              aria-describedby={showDescription ? id + '-description' : undefined}
              value={mode.key}
              checked={checked}
              onChange={() => handleModeChange(mode.key)}
              className="peer sr-only"
            />
            <span
              className="h-4 w-4 rounded-full border border-border-secondary 
                    peer-checked:border-[5px] peer-checked:border-accent
                    peer-checked:bg-surface-raised
                    transition-all duration-150 ease-in-out group-hover:border-border-tertiary"
            ></span>
          </span>
        </label>
      </div>
    );
  }
);

ModeSelectionItem.displayName = 'ModeSelectionItem';
