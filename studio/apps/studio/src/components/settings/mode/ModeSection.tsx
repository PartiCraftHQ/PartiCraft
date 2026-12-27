import { useEffect, useSyncExternalStore } from 'react';
import { defineMessages, useIntl } from '../../../i18n';
import { allAgentModes, ModeSelectionItem } from './ModeSelectionItem';
import { useConfig } from '../../ConfigContext';

const i18n = defineMessages({
  failedToSave: { id: 'inlineEditText.failedToSave', defaultMessage: 'Failed to save' },
});

type Upsert = ReturnType<typeof useConfig>['upsert'];
type Config = ReturnType<typeof useConfig>['config'];
type Selection = { mode?: string; failed?: string; pending: boolean };

// ConfigProvider keeps upsert stable. Reopening settings must join any saves still in flight.
const queues = new WeakMap<Upsert, ReturnType<typeof createModeQueue>>();

function createModeQueue(upsert: Upsert) {
  const listeners = new Set<() => void>();
  const choices: string[] = [];
  let selection: Selection = { pending: false };
  let configAtClick: Config | undefined;

  function releaseIfClosed() {
    // Once the queue drains offscreen, the next mount should use the provider's latest config.
    if (!listeners.size && !selection.pending) {
      configAtClick = undefined;
      selection = { pending: false, failed: selection.failed };
    }
  }

  function publish(next: Selection) {
    selection = next;
    listeners.forEach((notify) => notify());
  }

  async function save(confirmed: string) {
    while (choices.length) {
      const mode = choices[0];
      let failed: string | undefined;
      try {
        await upsert('PARTICRAFT_MODE', mode, false);
        confirmed = mode;
      } catch {
        failed = mode;
      }
      choices.shift();
      if (failed && !choices.length) configAtClick = undefined;
      publish({ mode: choices.at(-1) ?? confirmed, pending: choices.length > 0, failed });
      releaseIfClosed();
    }
  }

  return {
    subscribe(notify: () => void) {
      listeners.add(notify);
      return () => {
        listeners.delete(notify);
        releaseIfClosed();
      };
    },
    snapshot: () => selection,
    select(mode: string, current: string, config: Config) {
      if (mode === current) return;
      configAtClick = config;
      choices.push(mode);
      publish({ mode, pending: true });
      if (choices.length === 1) void save(current);
    },
    acknowledge(config: Config, configured: string) {
      // A → B → A must see a fresh reload of A, not the snapshot from before the clicks.
      if (!selection.pending && config !== configAtClick && selection.mode === configured) {
        configAtClick = undefined;
        publish({ ...selection, mode: undefined });
      }
    },
  };
}

export const ModeSection = () => {
  const intl = useIntl();
  const { config, upsert } = useConfig();
  let queue = queues.get(upsert);
  if (!queue) {
    queue = createModeQueue(upsert);
    queues.set(upsert, queue);
  }
  const selection = useSyncExternalStore(queue.subscribe, queue.snapshot);
  const configured = (config.PARTICRAFT_MODE ?? 'auto') as string;
  const currentMode = selection.mode ?? configured;
  const failedMode = allAgentModes.find((mode) => mode.key === selection.failed);

  useEffect(() => {
    queue.acknowledge(config, configured);
  }, [queue, config, configured, selection]);

  return (
    <div className="space-y-1">
      {allAgentModes.map((mode) => (
        <ModeSelectionItem
          key={mode.key}
          mode={mode}
          currentMode={currentMode}
          showDescription={true}
          handleModeChange={(mode) => queue.select(mode, currentMode, config)}
        />
      ))}
      {failedMode && (
        <div role="alert" className="px-2.5 text-xs text-text-secondary">
          {intl.formatMessage(failedMode.labelDescriptor)} · {intl.formatMessage(i18n.failedToSave)}
        </div>
      )}
    </div>
  );
};
