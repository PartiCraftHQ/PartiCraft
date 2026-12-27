import { useEffect, useState } from 'react';
import { ModeSection } from '../mode/ModeSection';
import { DictationSettings } from '../dictation/DictationSettings';
import { SecurityToggle } from '../security/SecurityToggle';
import { ResponseStylesSection } from '../response_styles/ResponseStylesSection';
import AgentLoopSettings from '../AgentLoopSettings';
import { Card, CardContent, CardHeader, CardTitle } from '../../ui/card';
import { Switch } from '../../ui/switch';
import { Button } from '../../ui/button';
import { defineMessages, useIntl } from '../../../i18n';
import type { BusySendMode, SendKeyMode, ToolCollapseMode } from '../../../utils/settings';
import {
  hydrateUiAppearancePreferences,
  updateUiAppearancePreference,
  useUiPreferences,
} from '../../../utils/uiPreferences';

const i18n = defineMessages({
  modeTitle: {
    id: 'chatSettings.modeTitle',
    defaultMessage: 'Default Mode',
  },
  responseStylesTitle: {
    id: 'chatSettings.responseStylesTitle',
    defaultMessage: 'Response Styles',
  },
  readingPrefsTitle: {
    id: 'chatSettings.readingPrefs.title',
    defaultMessage: 'Interaction & Streaming',
  },
  sendKeyTitle: {
    id: 'chatSettings.sendKey.title',
    defaultMessage: 'Send shortcut',
  },
  sendKeyDesc: {
    id: 'chatSettings.sendKey.description',
    defaultMessage: 'Choose whether Enter sends immediately or inserts a new line.',
  },
  sendKeyEnter: {
    id: 'chatSettings.sendKey.enter',
    defaultMessage: 'Enter to send',
  },
  sendKeyCtrlEnter: {
    id: 'chatSettings.sendKey.ctrlEnter',
    defaultMessage: 'Ctrl+Enter to send',
  },
  sendKeyCmdEnter: {
    id: 'chatSettings.sendKey.cmdEnter',
    defaultMessage: 'Cmd+Enter to send',
  },
  busySendTitle: {
    id: 'chatSettings.busySend.title',
    defaultMessage: 'Send while responding',
  },
  busySendDesc: {
    id: 'chatSettings.busySend.description',
    defaultMessage: 'Choose how new messages are handled while a response is running.',
  },
  busySendQueue: {
    id: 'chatSettings.busySend.queue',
    defaultMessage: 'Add to queue',
  },
  busySendInterrupt: {
    id: 'chatSettings.busySend.interrupt',
    defaultMessage: 'Interrupt and send',
  },
  toolCollapseTitle: {
    id: 'chatSettings.toolCollapse.title',
    defaultMessage: 'Thinking & tool activity folding',
  },
  toolCollapseDesc: {
    id: 'chatSettings.toolCollapse.description',
    defaultMessage: 'Control how thinking steps and tool logs expand during and after a turn.',
  },
  toolCollapseAuto: {
    id: 'chatSettings.toolCollapse.auto',
    defaultMessage: 'Auto-fold when done',
  },
  toolCollapseCollapsed: {
    id: 'chatSettings.toolCollapse.collapsed',
    defaultMessage: 'Collapsed',
  },
  toolCollapseExpanded: {
    id: 'chatSettings.toolCollapse.expanded',
    defaultMessage: 'Expanded',
  },
  autoScrollTitle: {
    id: 'chatSettings.autoScroll.title',
    defaultMessage: 'Auto-scroll during streaming',
  },
  autoScrollDesc: {
    id: 'chatSettings.autoScroll.description',
    defaultMessage: 'Follow new output automatically unless you scroll upward to read earlier text.',
  },
  showTurnMetadataTitle: {
    id: 'chatSettings.showTurnMetadata.title',
    defaultMessage: 'Show turn metadata footer',
  },
  showTurnMetadataDesc: {
    id: 'chatSettings.showTurnMetadata.description',
    defaultMessage: 'Display model name, duration, and token count below completed assistant turns.',
  },
  customInstructionsTitle: {
    id: 'chatSettings.customInstructions.title',
    defaultMessage: 'Global Custom Instructions',
  },
  customInstructionsPlaceholder: {
    id: 'chatSettings.customInstructions.placeholder',
    defaultMessage:
      'Example: Default to SI units (m, kg, s, Pa). Include dimensionless numbers and keep plots monochrome.',
  },
  customInstructionsSave: {
    id: 'chatSettings.customInstructions.save',
    defaultMessage: 'Save instructions',
  },
  customInstructionsSaved: {
    id: 'chatSettings.customInstructions.saved',
    defaultMessage: 'Saved',
  },
});

export default function ChatSettingsSection() {
  const intl = useIntl();
  const prefs = useUiPreferences();
  const isMac = typeof window !== 'undefined' && window.electron?.platform === 'darwin';
  const [instructionsDraft, setInstructionsDraft] = useState(prefs.globalCustomInstructions);
  const [savedIndicator, setSavedIndicator] = useState(false);

  useEffect(() => {
    void hydrateUiAppearancePreferences();
  }, []);

  useEffect(() => {
    setInstructionsDraft(prefs.globalCustomInstructions);
  }, [prefs.globalCustomInstructions]);

  const persistInstructions = async (value: string) => {
    if (value === prefs.globalCustomInstructions) return;
    await updateUiAppearancePreference('globalCustomInstructions', value);
    setSavedIndicator(true);
    window.setTimeout(() => setSavedIndicator(false), 1800);
  };

  return (
    <div className="space-y-4 pb-4" data-testid="chat-settings-section">
      {/* 1. Default Mode & Security Confirmation */}
      <Card>
        <CardHeader className="pb-0">
          <CardTitle>{intl.formatMessage(i18n.modeTitle)}</CardTitle>
        </CardHeader>
        <CardContent className="divide-y divide-border-primary px-2 pt-2">
          <div className="pb-2">
            <ModeSection />
          </div>
          <div className="pt-2">
            <SecurityToggle />
          </div>
        </CardContent>
      </Card>

      {/* 2. Interaction & Streaming Behavior */}
      <Card>
        <CardHeader className="pb-0">
          <CardTitle>{intl.formatMessage(i18n.readingPrefsTitle)}</CardTitle>
        </CardHeader>
        <CardContent className="divide-y divide-border-primary px-4 pt-2">
          {/* Send keybinding */}
          <div className="flex flex-wrap items-center justify-between gap-4 py-3 first:pt-1 last:pb-1">
            <div>
              <h3 className="text-sm font-medium text-text-primary">
                {intl.formatMessage(i18n.sendKeyTitle)}
              </h3>
              <p className="mt-0.5 max-w-md text-xs leading-relaxed text-text-secondary">
                {intl.formatMessage(i18n.sendKeyDesc)}
              </p>
            </div>
            <div
              role="radiogroup"
              aria-label={intl.formatMessage(i18n.sendKeyTitle)}
              className="inline-flex shrink-0 gap-0.5 rounded-xl border border-border-primary bg-background-secondary p-0.5"
            >
              {(
                [
                  ['enter', i18n.sendKeyEnter],
                  ['ctrl_enter', isMac ? i18n.sendKeyCmdEnter : i18n.sendKeyCtrlEnter],
                ] as const
              ).map(([mode, msg]) => {
                const active = prefs.sendKeyMode === mode;
                return (
                  <button
                    key={mode}
                    type="button"
                    role="radio"
                    aria-checked={active}
                    data-testid={`send-key-mode-${mode}`}
                    onClick={() =>
                      void updateUiAppearancePreference('sendKeyMode', mode as SendKeyMode)
                    }
                    className={`rounded-lg px-2.5 py-1 text-xs transition-colors ${
                      active
                        ? 'bg-surface-raised font-medium text-text-primary shadow-sm ring-1 ring-border-secondary'
                        : 'text-text-secondary hover:text-text-primary'
                    }`}
                  >
                    {intl.formatMessage(msg)}
                  </button>
                );
              })}
            </div>
          </div>

          {/* Send behavior while responding */}
          <div className="flex flex-wrap items-center justify-between gap-4 py-3 first:pt-1 last:pb-1">
            <div>
              <h3 className="text-sm font-medium text-text-primary">
                {intl.formatMessage(i18n.busySendTitle)}
              </h3>
              <p className="mt-0.5 max-w-md text-xs leading-relaxed text-text-secondary">
                {intl.formatMessage(i18n.busySendDesc)}
              </p>
            </div>
            <div
              role="radiogroup"
              aria-label={intl.formatMessage(i18n.busySendTitle)}
              className="inline-flex shrink-0 gap-0.5 rounded-xl border border-border-primary bg-background-secondary p-0.5"
            >
              {(
                [
                  ['queue', i18n.busySendQueue],
                  ['interrupt', i18n.busySendInterrupt],
                ] as const
              ).map(([mode, msg]) => {
                const active = prefs.busySendMode === mode;
                return (
                  <button
                    key={mode}
                    type="button"
                    role="radio"
                    aria-checked={active}
                    data-testid={`busy-send-mode-${mode}`}
                    onClick={() =>
                      void updateUiAppearancePreference('busySendMode', mode as BusySendMode)
                    }
                    className={`rounded-lg px-2.5 py-1 text-xs transition-colors ${
                      active
                        ? 'bg-surface-raised font-medium text-text-primary shadow-sm ring-1 ring-border-secondary'
                        : 'text-text-secondary hover:text-text-primary'
                    }`}
                  >
                    {intl.formatMessage(msg)}
                  </button>
                );
              })}
            </div>
          </div>

          {/* Tool & thinking collapse policy */}
          <div className="flex flex-wrap items-center justify-between gap-4 py-3 first:pt-1 last:pb-1">
            <div>
              <h3 className="text-sm font-medium text-text-primary">
                {intl.formatMessage(i18n.toolCollapseTitle)}
              </h3>
              <p className="mt-0.5 max-w-md text-xs leading-relaxed text-text-secondary">
                {intl.formatMessage(i18n.toolCollapseDesc)}
              </p>
            </div>
            <div
              role="radiogroup"
              aria-label={intl.formatMessage(i18n.toolCollapseTitle)}
              className="inline-flex shrink-0 gap-0.5 rounded-xl border border-border-primary bg-background-secondary p-0.5"
            >
              {(
                [
                  ['auto_collapse_done', i18n.toolCollapseAuto],
                  ['collapsed', i18n.toolCollapseCollapsed],
                  ['expanded', i18n.toolCollapseExpanded],
                ] as const
              ).map(([mode, msg]) => {
                const active = prefs.toolCollapseMode === mode;
                return (
                  <button
                    key={mode}
                    type="button"
                    role="radio"
                    aria-checked={active}
                    data-testid={`tool-collapse-mode-${mode}`}
                    onClick={() =>
                      void updateUiAppearancePreference(
                        'toolCollapseMode',
                        mode as ToolCollapseMode
                      )
                    }
                    className={`rounded-lg px-2.5 py-1 text-xs transition-colors ${
                      active
                        ? 'bg-surface-raised font-medium text-text-primary shadow-sm ring-1 ring-border-secondary'
                        : 'text-text-secondary hover:text-text-primary'
                    }`}
                  >
                    {intl.formatMessage(msg)}
                  </button>
                );
              })}
            </div>
          </div>

          {/* Streaming auto-scroll */}
          <div className="flex items-center justify-between gap-4 py-3 first:pt-1 last:pb-1">
            <div>
              <h3 className="text-sm font-medium text-text-primary">
                {intl.formatMessage(i18n.autoScrollTitle)}
              </h3>
              <p className="mt-0.5 max-w-md text-xs leading-relaxed text-text-secondary">
                {intl.formatMessage(i18n.autoScrollDesc)}
              </p>
            </div>
            <Switch
              checked={prefs.autoScrollStreaming}
              onCheckedChange={(checked) =>
                void updateUiAppearancePreference('autoScrollStreaming', checked)
              }
              aria-label={intl.formatMessage(i18n.autoScrollTitle)}
              variant="mono"
            />
          </div>

          {/* Turn metadata footer */}
          <div className="flex items-center justify-between gap-4 py-3 first:pt-1 last:pb-1">
            <div>
              <h3 className="text-sm font-medium text-text-primary">
                {intl.formatMessage(i18n.showTurnMetadataTitle)}
              </h3>
              <p className="mt-0.5 max-w-md text-xs leading-relaxed text-text-secondary">
                {intl.formatMessage(i18n.showTurnMetadataDesc)}
              </p>
            </div>
            <Switch
              checked={prefs.showTurnMetadata}
              onCheckedChange={(checked) =>
                void updateUiAppearancePreference('showTurnMetadata', checked)
              }
              aria-label={intl.formatMessage(i18n.showTurnMetadataTitle)}
              variant="mono"
            />
          </div>
        </CardContent>
      </Card>

      {/* 3. Response Styles */}
      <Card>
        <CardHeader className="pb-0">
          <CardTitle>{intl.formatMessage(i18n.responseStylesTitle)}</CardTitle>
        </CardHeader>
        <CardContent className="px-2 pt-2">
          <ResponseStylesSection />
        </CardContent>
      </Card>

      {/* 4. Global Custom Instructions */}
      <Card>
        <CardHeader className="pb-0">
          <CardTitle>{intl.formatMessage(i18n.customInstructionsTitle)}</CardTitle>
        </CardHeader>
        <CardContent className="px-4 pb-4 pt-3">
          <textarea
            data-testid="global-custom-instructions-input"
            aria-label={intl.formatMessage(i18n.customInstructionsTitle)}
            value={instructionsDraft}
            onChange={(event) => setInstructionsDraft(event.target.value)}
            onBlur={() => void persistInstructions(instructionsDraft)}
            rows={4}
            placeholder={intl.formatMessage(i18n.customInstructionsPlaceholder)}
            className="w-full resize-y rounded-xl border border-border-primary bg-background-primary px-3 py-2 text-xs leading-relaxed text-text-primary placeholder:text-text-tertiary focus:border-border-tertiary focus:outline-none"
          />
          <div className="mt-2 flex items-center justify-end gap-2">
            {savedIndicator && (
              <span className="font-mono text-xs leading-[1.45] text-text-secondary" role="status">
                {intl.formatMessage(i18n.customInstructionsSaved)}
              </span>
            )}
            <Button
              type="button"
              size="sm"
              variant="secondary"
              data-testid="global-custom-instructions-save"
              className="h-7 rounded-lg px-2.5 text-xs"
              disabled={instructionsDraft === prefs.globalCustomInstructions}
              onClick={() => void persistInstructions(instructionsDraft)}
            >
              {intl.formatMessage(i18n.customInstructionsSave)}
            </Button>
          </div>
        </CardContent>
      </Card>

      {/* 5. Voice Dictation */}
      <Card>
        <CardContent className="px-2">
          <DictationSettings />
        </CardContent>
      </Card>

      {/* 6. Autonomous Agent Loop Policy (consolidated from removed External Backend tab) */}
      <AgentLoopSettings />
    </div>
  );
}
