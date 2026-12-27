import { type ReactNode, useEffect, useState } from 'react';
import { useConfig } from '../ConfigContext';
import { Input } from '../ui/input';
import { Switch } from '../ui/switch';
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from '../ui/card';
import { defineMessages, useIntl } from '../../i18n';

const i18n = defineMessages({
  title: {
    id: 'settings.agentLoop.title',
    defaultMessage: 'Agent Loop',
  },
  description: {
    id: 'settings.agentLoop.description',
    defaultMessage: 'Use the operation-based agent loop. Turn this off to use the legacy loop.',
  },
  operationsHeading: {
    id: 'settings.agentLoop.operations.heading',
    defaultMessage: 'Configurable operations',
  },
  enableOperation: {
    id: 'settings.agentLoop.operations.enable',
    defaultMessage: 'Enable {operation}',
  },
  slashCommandsTitle: {
    id: 'settings.agentLoop.operations.slashCommands.title',
    defaultMessage: 'Slash commands',
  },
  slashCommandsDescription: {
    id: 'settings.agentLoop.operations.slashCommands.description',
    defaultMessage: 'Recognizes commands such as /compact, /skills, and recipe shortcuts.',
  },
  maxTurnsTitle: {
    id: 'settings.agentLoop.operations.maxTurns.title',
    defaultMessage: 'Max turns',
  },
  maxTurnsDescription: {
    id: 'settings.agentLoop.operations.maxTurns.description',
    defaultMessage: 'Stops autonomous work and asks the user before continuing.',
  },
  contextCompactionTitle: {
    id: 'settings.agentLoop.operations.contextCompaction.title',
    defaultMessage: 'Context compaction',
  },
  contextCompactionDescription: {
    id: 'settings.agentLoop.operations.contextCompaction.description',
    defaultMessage:
      'Folds earlier tool results in model requests at the selected context usage. Session history stays intact.',
  },
  toolPairCompactionTitle: {
    id: 'settings.agentLoop.operations.toolPairCompaction.title',
    defaultMessage: 'Tool pair compaction',
  },
  toolPairCompactionDescription: {
    id: 'settings.agentLoop.operations.toolPairCompaction.description',
    defaultMessage: 'Summarizes older tool calls and results to reduce context in later turns.',
  },
  tokenBudgetAlertTitle: {
    id: 'settings.agentLoop.operations.tokenBudgetAlert.title',
    defaultMessage: 'Token consumption alert',
  },
  tokenBudgetAlertDescription: {
    id: 'settings.agentLoop.operations.tokenBudgetAlert.description',
    defaultMessage:
      'Asks whether to continue in chat when uncached input tokens in a turn reach the threshold. Turn off to run without prompts.',
  },
  tokenBudgetThresholdLabel: {
    id: 'settings.agentLoop.operations.tokenBudgetAlert.thresholdLabel',
    defaultMessage: 'Token threshold',
  },
  turnsLabel: {
    id: 'settings.agentLoop.operations.turns.label',
    defaultMessage: 'Turns',
  },
  thresholdLabel: {
    id: 'settings.agentLoop.operations.threshold.label',
    defaultMessage: 'Threshold %',
  },
});

type NumberSetting = 'maxTurns' | 'compactionThreshold' | 'tokenBudgetThreshold';

type NumberSettings = Record<NumberSetting, string>;

const DEFAULT_TOKEN_BUDGET_THRESHOLD = 300_000;
const MIN_TOKEN_BUDGET_THRESHOLD = 10_000;
const MAX_TOKEN_BUDGET_THRESHOLD = 50_000_000;

const defaultNumberSettings: NumberSettings = {
  maxTurns: '0',
  compactionThreshold: '75',
  tokenBudgetThreshold: String(DEFAULT_TOKEN_BUDGET_THRESHOLD),
};

function readNumber(value: unknown, fallback: number) {
  return typeof value === 'number' && Number.isFinite(value) ? value : fallback;
}

function OperationRow({
  title,
  description,
  enabled,
  onEnabledChange,
  children,
}: {
  title: string;
  description: string;
  enabled?: boolean;
  onEnabledChange?: (checked: boolean) => void;
  children?: ReactNode;
}) {
  const intl = useIntl();

  const hasToggle = enabled !== undefined && onEnabledChange !== undefined;

  return (
    <div className="border-t border-border-primary py-3 first:border-t-0">
      <div className="min-w-0">
        <div className="flex items-center gap-2">
          {hasToggle && (
            <input
              type="checkbox"
              aria-label={intl.formatMessage(i18n.enableOperation, { operation: title })}
              checked={enabled}
              onChange={(event) => onEnabledChange(event.target.checked)}
              className="h-4 w-4 cursor-pointer rounded border-border-primary accent-[var(--pc-accent)]"
            />
          )}
          <h4 className="text-sm font-medium text-text-primary">{title}</h4>
        </div>
        <p className={`mt-0.5 text-xs text-text-secondary ${hasToggle ? 'pl-6' : ''}`}>
          {description}
        </p>
      </div>
      {children && (
        <div className={`mt-3 flex items-center gap-3 ${hasToggle ? 'pl-6' : ''}`}>{children}</div>
      )}
    </div>
  );
}

function NumberInput({
  label,
  value,
  min,
  max,
  step = 1,
  inputClassName = 'w-24',
  onChange,
  onBlur,
}: {
  label: string;
  value: string;
  min: number;
  max: number;
  step?: number;
  inputClassName?: string;
  onChange: (value: string) => void;
  onBlur: () => void;
}) {
  return (
    <label className="flex items-center gap-2 text-xs text-text-secondary">
      <span>{label}</span>
      <Input
        type="number"
        value={value}
        min={min}
        max={max}
        step={step}
        onChange={(event) => onChange(event.target.value)}
        onBlur={onBlur}
        className={`font-mono tabular-nums ${inputClassName}`}
      />
    </label>
  );
}

export default function AgentLoopSettings() {
  const intl = useIntl();
  const { read, upsert } = useConfig();
  const [enabled, setEnabled] = useState(true);
  const [slashCommandsEnabled, setSlashCommandsEnabled] = useState(true);
  const [toolPairCompactionEnabled, setToolPairCompactionEnabled] = useState(true);
  const [tokenBudgetPromptEnabled, setTokenBudgetPromptEnabled] = useState(true);
  const [numbers, setNumbers] = useState(defaultNumberSettings);

  useEffect(() => {
    let active = true;

    Promise.all([
      window.electron.getSetting('useLegacyAgentLoop'),
      read('PARTICRAFT_MAX_TURNS', false),
      read('PARTICRAFT_AUTO_COMPACT_THRESHOLD', false),
      read('PARTICRAFT_SLASH_COMMANDS_ENABLED', false),
      read('PARTICRAFT_TOOL_PAIR_SUMMARIZATION', false),
      read('PARTICRAFT_TOKEN_BUDGET_PROMPT_ENABLED', false),
      read('PARTICRAFT_MAX_TURN_UNCACHED_INPUT_TOKENS', false),
    ]).then(
      ([
        useLegacyAgentLoop,
        maxTurns,
        compactionThreshold,
        slashCommands,
        toolPairCompaction,
        tokenBudgetPrompt,
        tokenBudgetThreshold,
      ]) => {
        if (!active) return;

        setEnabled(!useLegacyAgentLoop);
        setSlashCommandsEnabled(typeof slashCommands === 'boolean' ? slashCommands : true);
        setToolPairCompactionEnabled(
          typeof toolPairCompaction === 'boolean' ? toolPairCompaction : true
        );
        setTokenBudgetPromptEnabled(
          typeof tokenBudgetPrompt === 'boolean' ? tokenBudgetPrompt : true
        );
        const parsedThreshold = readNumber(tokenBudgetThreshold, DEFAULT_TOKEN_BUDGET_THRESHOLD);
        setNumbers({
          maxTurns: String(readNumber(maxTurns, 0)),
          compactionThreshold: String(
            Number(
              (
                (typeof compactionThreshold === 'number' &&
                compactionThreshold > 0 &&
                compactionThreshold <= 1
                  ? compactionThreshold
                  : 0.75) * 100
              ).toFixed(2)
            )
          ),
          tokenBudgetThreshold: String(
            parsedThreshold > 0 ? Math.round(parsedThreshold) : DEFAULT_TOKEN_BUDGET_THRESHOLD
          ),
        });
      }
    );

    return () => {
      active = false;
    };
  }, [read]);

  const setNumber = (setting: NumberSetting, value: string) => {
    setNumbers((current) => ({ ...current, [setting]: value }));
  };

  const saveNumber = async (
    setting: NumberSetting,
    configKey: string,
    min: number,
    max: number,
    serialize: (value: number) => number = (value) => value,
    integer = true,
    emptyFallback = min
  ) => {
    const raw = numbers[setting].trim();
    const parsed = raw === '' ? emptyFallback : Number(raw);
    const clamped = Math.min(max, Math.max(min, Number.isFinite(parsed) ? parsed : emptyFallback));
    const value = integer ? Math.round(clamped) : clamped;
    setNumber(setting, String(value));
    await upsert(configKey, serialize(value), false);
  };

  const handleAgentLoopToggle = async (checked: boolean) => {
    setEnabled(checked);
    await window.electron.setSetting('useLegacyAgentLoop', !checked);
  };

  const handleToolPairCompactionToggle = async (checked: boolean) => {
    setToolPairCompactionEnabled(checked);
    await upsert('PARTICRAFT_TOOL_PAIR_SUMMARIZATION', checked, false);
  };

  const handleSlashCommandsToggle = async (checked: boolean) => {
    setSlashCommandsEnabled(checked);
    await upsert('PARTICRAFT_SLASH_COMMANDS_ENABLED', checked, false);
  };

  const handleTokenBudgetPromptToggle = async (checked: boolean) => {
    setTokenBudgetPromptEnabled(checked);
    await upsert('PARTICRAFT_TOKEN_BUDGET_PROMPT_ENABLED', checked, false);
  };

  return (
    <section>
      <Card>
        <CardHeader>
          <div className="flex items-center justify-between gap-6">
            <div>
              <CardTitle className="font-medium">{intl.formatMessage(i18n.title)}</CardTitle>
              <CardDescription className="mt-1">
                {intl.formatMessage(i18n.description)}
              </CardDescription>
            </div>
            <Switch checked={enabled} onCheckedChange={handleAgentLoopToggle} variant="mono" />
          </div>
        </CardHeader>

        {enabled && (
          <CardContent className="px-4">
            <h3 className="mb-1 text-xs font-semibold uppercase tracking-wider text-text-secondary">
              {intl.formatMessage(i18n.operationsHeading)}
            </h3>

            <OperationRow
              title={intl.formatMessage(i18n.slashCommandsTitle)}
              description={intl.formatMessage(i18n.slashCommandsDescription)}
              enabled={slashCommandsEnabled}
              onEnabledChange={handleSlashCommandsToggle}
            />

            <OperationRow
              title={intl.formatMessage(i18n.maxTurnsTitle)}
              description={intl.formatMessage(i18n.maxTurnsDescription)}
            >
              <NumberInput
                label={intl.formatMessage(i18n.turnsLabel)}
                value={numbers.maxTurns}
                min={0}
                max={10000}
                onChange={(value) => setNumber('maxTurns', value)}
                onBlur={() => saveNumber('maxTurns', 'PARTICRAFT_MAX_TURNS', 0, 10000, (v) => v, true, 0)}
              />
            </OperationRow>

            <OperationRow
              title={intl.formatMessage(i18n.tokenBudgetAlertTitle)}
              description={intl.formatMessage(i18n.tokenBudgetAlertDescription)}
              enabled={tokenBudgetPromptEnabled}
              onEnabledChange={handleTokenBudgetPromptToggle}
            >
              {tokenBudgetPromptEnabled && (
                <NumberInput
                  label={intl.formatMessage(i18n.tokenBudgetThresholdLabel)}
                  value={numbers.tokenBudgetThreshold}
                  min={MIN_TOKEN_BUDGET_THRESHOLD}
                  max={MAX_TOKEN_BUDGET_THRESHOLD}
                  step={10000}
                  inputClassName="w-32"
                  onChange={(value) => setNumber('tokenBudgetThreshold', value)}
                  onBlur={() =>
                    saveNumber(
                      'tokenBudgetThreshold',
                      'PARTICRAFT_MAX_TURN_UNCACHED_INPUT_TOKENS',
                      MIN_TOKEN_BUDGET_THRESHOLD,
                      MAX_TOKEN_BUDGET_THRESHOLD,
                      (v) => v,
                      true,
                      DEFAULT_TOKEN_BUDGET_THRESHOLD
                    )
                  }
                />
              )}
            </OperationRow>

            <OperationRow
              title={intl.formatMessage(i18n.contextCompactionTitle)}
              description={intl.formatMessage(i18n.contextCompactionDescription)}
            >
              <NumberInput
                label={intl.formatMessage(i18n.thresholdLabel)}
                value={numbers.compactionThreshold}
                min={1}
                max={99}
                step={0.1}
                onChange={(value) => setNumber('compactionThreshold', value)}
                onBlur={() =>
                  saveNumber(
                    'compactionThreshold',
                    'PARTICRAFT_AUTO_COMPACT_THRESHOLD',
                    1,
                    99,
                    (value) => value / 100,
                    false,
                    75
                  )
                }
              />
            </OperationRow>

            <OperationRow
              title={intl.formatMessage(i18n.toolPairCompactionTitle)}
              description={intl.formatMessage(i18n.toolPairCompactionDescription)}
              enabled={toolPairCompactionEnabled}
              onEnabledChange={handleToolPairCompactionToggle}
            />
          </CardContent>
        )}
      </Card>
    </section>
  );
}
