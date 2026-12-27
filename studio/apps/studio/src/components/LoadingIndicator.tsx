import AssistantLogo from './AssistantLogo';
import AnimatedIcons from './AnimatedIcons';
import FlyingBird from './FlyingBird';
import { WorkIcon } from './ToolActivityMarker';
import { ChatState } from '../types/chatState';
import { defineMessages, useIntl } from '../i18n';
import { hasRunningEllipsis } from '../utils';

interface LoadingIndicatorProps {
  message?: string;
  chatState?: ChatState;
}

const i18n = defineMessages({
  loadingConversation: {
    id: 'loadingAssistant.loadingConversation',
    defaultMessage: 'loading conversation...',
  },
  thinking: {
    id: 'loadingAssistant.thinking',
    defaultMessage: 'Thinking…',
  },
  streaming: {
    id: 'loadingAssistant.streaming',
    defaultMessage: 'Working…',
  },
  waiting: {
    id: 'loadingAssistant.waiting',
    defaultMessage: 'Waiting for your input…',
  },
  compacting: {
    id: 'loadingAssistant.compacting',
    defaultMessage: 'Compacting the conversation…',
  },
  idle: {
    id: 'loadingAssistant.idle',
    defaultMessage: 'Working…',
  },
  restartingAgent: {
    id: 'loadingAssistant.restartingAgent',
    defaultMessage: 'restarting session...',
  },
});

const STATE_ICONS: Record<ChatState, React.ReactNode> = {
  [ChatState.LoadingConversation]: <AnimatedIcons className="flex-shrink-0" cycleInterval={600} />,
  [ChatState.Thinking]: (
    <span className="inline-flex flex-shrink-0 text-text-secondary">
      <WorkIcon name="think" size={16} />
    </span>
  ),
  [ChatState.Streaming]: <FlyingBird className="flex-shrink-0" cycleInterval={150} />,
  [ChatState.WaitingForUserInput]: (
    <AnimatedIcons className="flex-shrink-0" cycleInterval={600} variant="waiting" />
  ),
  [ChatState.Compacting]: <AnimatedIcons className="flex-shrink-0" cycleInterval={600} />,
  [ChatState.Idle]: <AssistantLogo size="small" hover={false} />,
  [ChatState.RestartingAgent]: <AnimatedIcons className="flex-shrink-0" cycleInterval={600} />,
};

const STATE_MESSAGE_KEYS: Record<ChatState, keyof typeof i18n> = {
  [ChatState.LoadingConversation]: 'loadingConversation',
  [ChatState.Thinking]: 'thinking',
  [ChatState.Streaming]: 'streaming',
  [ChatState.WaitingForUserInput]: 'waiting',
  [ChatState.Compacting]: 'compacting',
  [ChatState.Idle]: 'idle',
  [ChatState.RestartingAgent]: 'restartingAgent',
};

const LoadingIndicator = ({ message, chatState = ChatState.Idle }: LoadingIndicatorProps) => {
  const intl = useIntl();
  const displayMessage = message || intl.formatMessage(i18n[STATE_MESSAGE_KEYS[chatState]]);
  const icon = STATE_ICONS[chatState];

  return (
    <div className="w-full animate-fade-slide-up py-1.5">
      <div
        data-testid="loading-indicator"
        className="inline-flex items-center gap-2 py-1 text-xs text-text-secondary"
      >
        {icon}
        <span className={hasRunningEllipsis(displayMessage) ? 'pc-text-shimmer' : undefined}>
          {displayMessage}
        </span>
      </div>
    </div>
  );
};

export default LoadingIndicator;
