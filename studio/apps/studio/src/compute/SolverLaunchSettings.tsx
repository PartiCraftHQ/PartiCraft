import { useEffect, useState } from 'react';
import { defineMessages, useIntl } from '../i18n';
import type { SolverInstallation, SolverLaunchConfiguration } from './types';

const messages = defineMessages({
  title: { id: 'compute.launch.title', defaultMessage: 'Startup environment (optional)' },
  script: { id: 'compute.launch.script', defaultMessage: 'Initialization BAT or CMD script' },
  help: {
    id: 'compute.launch.help',
    defaultMessage:
      'Leave blank to use the installation launcher as provided. After saving, detect again; new validations and jobs will use this setting.',
  },
  argument: { id: 'compute.launch.argument', defaultMessage: 'Argument {index}' },
  add: { id: 'compute.launch.add', defaultMessage: 'Add argument' },
  remove: { id: 'compute.launch.remove', defaultMessage: 'Remove argument {index}' },
  argumentHelp: {
    id: 'compute.launch.argumentHelp',
    defaultMessage: 'One argument per box. Spaces are preserved; do not add enclosing quotes.',
  },
  save: { id: 'compute.launch.save', defaultMessage: 'Save startup settings' },
  saved: {
    id: 'compute.launch.saved',
    defaultMessage: 'Saved. Detect the installation again to verify this startup environment.',
  },
});

export function SolverLaunchSettings({
  installation,
  disabled,
  onSave,
}: {
  installation: SolverInstallation;
  disabled: boolean;
  onSave(configuration: SolverLaunchConfiguration): Promise<void>;
}) {
  const intl = useIntl();
  const setup = JSON.stringify(installation.launch?.initialization ?? null);
  const [script, setScript] = useState('');
  const [argumentsList, setArgumentsList] = useState<string[]>([]);
  const [saving, setSaving] = useState(false);
  const [feedback, setFeedback] = useState('');
  const [error, setError] = useState('');
  useEffect(() => {
    const current = JSON.parse(setup) as SolverLaunchConfiguration['initialization'];
    setScript(current?.script ?? '');
    setArgumentsList(current?.arguments ?? []);
  }, [setup]);
  return (
    <details className="mt-3 border-t border-border-primary pt-2">
      <summary className="cursor-pointer text-xs text-text-secondary">
        {intl.formatMessage(messages.title)}
      </summary>
      <form
        className="mt-3 space-y-2"
        onSubmit={async (event) => {
          event.preventDefault();
          setSaving(true);
          setError('');
          setFeedback('');
          try {
            await onSave({
              initialization: script.trim()
                ? { script: script.trim(), arguments: argumentsList }
                : null,
            });
            setFeedback(intl.formatMessage(messages.saved));
          } catch (e) {
            setError(e instanceof Error ? e.message : String(e));
          } finally {
            setSaving(false);
          }
        }}
      >
        <p className="text-xs leading-relaxed text-text-secondary">
          {intl.formatMessage(messages.help)}
        </p>
        <fieldset disabled={disabled || saving} className="space-y-2 disabled:opacity-50">
          <label className="block space-y-1 text-xs text-text-secondary">
            <span>{intl.formatMessage(messages.script)}</span>
            <input
              value={script}
              onChange={(event) => setScript(event.target.value)}
              className="w-full rounded-lg border border-border-primary bg-transparent px-3 py-2 text-sm text-text-primary"
            />
          </label>
          {argumentsList.map((argument, index) => (
            <div key={index} className="flex items-center gap-2">
              <input
                aria-label={intl.formatMessage(messages.argument, { index: index + 1 })}
                value={argument}
                onChange={(event) =>
                  setArgumentsList((current) =>
                    current.map((value, item) => (item === index ? event.target.value : value))
                  )
                }
                className="min-w-0 flex-1 rounded-lg border border-border-primary bg-transparent px-3 py-2 text-sm text-text-primary"
              />
              <button
                type="button"
                aria-label={intl.formatMessage(messages.remove, { index: index + 1 })}
                onClick={() =>
                  setArgumentsList((current) => current.filter((_, item) => item !== index))
                }
                className="rounded-md px-2 py-1 text-sm text-text-secondary hover:bg-background-secondary"
              >
                ×
              </button>
            </div>
          ))}
          <p className="text-xs text-text-secondary">{intl.formatMessage(messages.argumentHelp)}</p>
          <div className="flex flex-wrap gap-3">
            <button
              type="button"
              onClick={() => setArgumentsList((current) => [...current, ''])}
              className="rounded-lg border border-border-primary px-3 py-2 text-xs text-text-secondary hover:bg-background-secondary"
            >
              {intl.formatMessage(messages.add)}
            </button>
            <button
              type="submit"
              className="rounded-lg bg-text-primary px-3 py-2 text-xs text-background-primary"
            >
              {intl.formatMessage(messages.save)}
            </button>
          </div>
        </fieldset>
        {error && (
          <p role="alert" className="text-xs text-red-600">
            {error}
          </p>
        )}
        {feedback && (
          <p role="status" className="text-xs text-text-secondary">
            {feedback}
          </p>
        )}
      </form>
    </details>
  );
}
