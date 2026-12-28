import { useEffect, useState } from 'react';
import { ChevronDown, RefreshCw, Settings, Volume2 } from 'lucide-react';
import { acpUpsertConfig } from '../../../acp/config';
import { UpdateNotificationPopover, useAppUpdates } from '../../Layout/UpdateNotificationPopover';
import { TianixMark } from '../../TianixMark';
import { defineMessages, useIntl } from '../../../i18n';
import { Switch } from '../../ui/switch';
import { Button } from '../../ui/button';
import { Dialog, DialogContent, DialogFooter, DialogHeader, DialogTitle } from '../../ui/dialog';
import {
  DropdownMenu,
  DropdownMenuContent,
  DropdownMenuRadioGroup,
  DropdownMenuRadioItem,
  DropdownMenuTrigger,
} from '../../ui/dropdown-menu';
import { Card, CardContent, CardHeader, CardTitle } from '../../ui/card';
import { SpellcheckToggle } from '../chat/SpellcheckToggle';
import { trackSettingToggled } from '../../../utils/analytics';
import { getRendererAppVersionTag } from '../../../utils/appVersion';
import type {
  CompletionSoundMode,
  LanguageSetting,
  NativeExecutionMode,
  ToastDurationMode,
} from '../../../utils/settings';
import {
  getUiAppearancePreferences,
  hydrateUiAppearancePreferences,
  subscribeUiAppearancePreferences,
  updateUiAppearancePreference,
} from '../../../utils/uiPreferences';
import { playTactileCompletionChime } from '../../../utils/completionSound';

const i18n = defineMessages({
  languageRegionTitle: {
    id: 'settings.general.languageRegion.title',
    defaultMessage: 'Language & Region',
  },
  languageTitle: { id: 'settings.language.title', defaultMessage: 'Language' },
  languageSystem: { id: 'settings.language.systemDefault', defaultMessage: 'System Default' },
  languageEnglish: { id: 'settings.language.english', defaultMessage: 'English' },
  languageChineseSimplified: {
    id: 'settings.language.zhCN',
    defaultMessage: 'Chinese (Simplified)',
  },
  languageRussian: { id: 'settings.language.russian', defaultMessage: 'Russian' },
  languageTurkish: { id: 'settings.language.turkish', defaultMessage: 'Turkish' },
  languageHindi: { id: 'settings.language.hindi', defaultMessage: 'Hindi' },
  languageJapanese: { id: 'settings.language.japanese', defaultMessage: 'Japanese' },
  languageSpanish: { id: 'settings.language.spanish', defaultMessage: 'Spanish' },
  languageKorean: { id: 'settings.language.korean', defaultMessage: 'Korean' },
  languageFrench: { id: 'settings.language.french', defaultMessage: 'French' },
  languageGerman: { id: 'settings.language.german', defaultMessage: 'German' },
  languageItalian: { id: 'settings.language.italian', defaultMessage: 'Italian' },
  languagePortuguese: { id: 'settings.language.portuguese', defaultMessage: 'Portuguese' },
  languageIndonesian: { id: 'settings.language.indonesian', defaultMessage: 'Indonesian' },
  languageMalay: { id: 'settings.language.malay', defaultMessage: 'Malay' },
  languageVietnamese: { id: 'settings.language.vietnamese', defaultMessage: 'Vietnamese' },
  languageChineseTraditional: {
    id: 'settings.language.zhTW',
    defaultMessage: 'Chinese (Traditional)',
  },
  notificationsCardTitle: {
    id: 'settings.general.notificationsSound.title',
    defaultMessage: 'Notifications & Sound',
  },
  notifications: { id: 'settings.notifications.title', defaultMessage: 'Notifications' },
  notificationsDesc: {
    id: 'settings.notifications.description',
    defaultMessage: 'Notifications are managed by your OS - {link}',
  },
  configGuide: { id: 'settings.notifications.configGuide', defaultMessage: 'Configuration guide' },
  openSettings: { id: 'settings.notifications.openSettings', defaultMessage: 'Open Settings' },
  taskNotifications: {
    id: 'settings.notifications.task.title',
    defaultMessage: 'Task completion notifications',
  },
  taskNotificationsDesc: {
    id: 'settings.notifications.task.description',
    defaultMessage: 'Notify when PartiCraft finishes a task while the window is in the background',
  },
  completionSoundTitle: {
    id: 'settings.notifications.completionSound.title',
    defaultMessage: 'Completion chime',
  },
  completionSoundDesc: {
    id: 'settings.notifications.completionSound.description',
    defaultMessage: 'Play a brief synthesized chime when a run or solver job finishes.',
  },
  completionSoundOff: {
    id: 'settings.notifications.completionSound.off',
    defaultMessage: 'Off',
  },
  completionSoundBackground: {
    id: 'settings.notifications.completionSound.backgroundOnly',
    defaultMessage: 'Background only',
  },
  completionSoundAlways: {
    id: 'settings.notifications.completionSound.always',
    defaultMessage: 'Always',
  },
  completionSoundPreview: {
    id: 'settings.notifications.completionSound.preview',
    defaultMessage: 'Preview',
  },
  toastDurationTitle: {
    id: 'settings.notifications.toastDuration.title',
    defaultMessage: 'Toast auto-dismiss duration',
  },
  toastDurationDesc: {
    id: 'settings.notifications.toastDuration.description',
    defaultMessage: 'How long top-right status notifications stay visible.',
  },
  toastDuration3s: {
    id: 'settings.notifications.toastDuration.3s',
    defaultMessage: '3s',
  },
  toastDuration5s: {
    id: 'settings.notifications.toastDuration.5s',
    defaultMessage: '5s',
  },
  toastDurationManual: {
    id: 'settings.notifications.toastDuration.manual',
    defaultMessage: 'Manual close',
  },
  toastQuietTitle: {
    id: 'settings.notifications.toastQuiet.title',
    defaultMessage: 'Quiet notifications',
  },
  toastQuietDesc: {
    id: 'settings.notifications.toastQuiet.description',
    defaultMessage: 'Only show errors and job completion notices; suppress routine success toasts.',
  },
  systemPolicyTitle: {
    id: 'settings.general.systemPolicy.title',
    defaultMessage: 'System & Runtime Policy',
  },
  telemetry: { id: 'settings.general.telemetry.title', defaultMessage: 'Anonymous usage statistics' },
  telemetryDesc: {
    id: 'settings.general.telemetry.description',
    defaultMessage:
      'Share anonymous version, GPU model, and solver module usage. Never includes projects, paths, or prompts.',
  },
  preventSleep: { id: 'settings.preventSleep.title', defaultMessage: 'Prevent Sleep' },
  preventSleepDesc: {
    id: 'settings.preventSleep.description',
    defaultMessage:
      'Keep your computer awake while PartiCraft is running a task (screen can still lock)',
  },
  menuBarIcon: { id: 'settings.menuBarIcon.title', defaultMessage: 'Menu bar icon' },
  menuBarIconDesc: {
    id: 'settings.menuBarIcon.description',
    defaultMessage: 'Show PartiCraft in the menu bar',
  },
  nativeExecution: { id: 'native.execution.setting', defaultMessage: 'Native CAD execution' },
  nativeExecutionDescription: {
    id: 'native.execution.setting_description',
    defaultMessage: 'Automatic chooses a separate CAD process when memory and the script allow it.',
  },
  nativeAuto: { id: 'native.execution.auto', defaultMessage: 'Automatic' },
  nativeInline: {
    id: 'native.execution.inline_setting',
    defaultMessage: 'Run in the view process',
  },
  nativeSaveError: {
    id: 'native.execution.setting_error',
    defaultMessage: 'The execution preference could not be saved. Please try again.',
  },
  aboutSupportTitle: {
    id: 'settings.general.aboutSupport.title',
    defaultMessage: 'About & Support',
  },
  checkUpdates: { id: 'appUpdate.check', defaultMessage: 'Check for updates' },
  autoCheck: { id: 'appUpdate.autoCheck', defaultMessage: 'Automatically check for updates' },
  upToDate: { id: 'appUpdate.upToDate', defaultMessage: 'Up to date' },
  checkFailed: { id: 'appUpdate.checkFailed', defaultMessage: 'Check failed' },
  saveFailed: { id: 'appUpdate.saveFailed', defaultMessage: 'Could not save setting' },
  reportBug: { id: 'settings.help.reportBug', defaultMessage: 'Report a Bug' },
  requestFeature: { id: 'settings.help.requestFeature', defaultMessage: 'Request a Feature' },
  notificationsModalTitle: {
    id: 'settings.notifications.modal.title',
    defaultMessage: 'How to Enable Notifications',
  },
  notificationsWinInstructions: {
    id: 'settings.notifications.modal.winInstructions',
    defaultMessage: 'To enable notifications on Windows:',
  },
  notificationsWinStep1: {
    id: 'settings.notifications.modal.winStep1',
    defaultMessage: 'Open Settings',
  },
  notificationsWinStep2: {
    id: 'settings.notifications.modal.winStep2',
    defaultMessage: 'Go to System > Notifications',
  },
  notificationsWinStep3: {
    id: 'settings.notifications.modal.winStep3',
    defaultMessage: 'Find and select PartiCraft in the application list',
  },
  notificationsWinStep4: {
    id: 'settings.notifications.modal.winStep4',
    defaultMessage: 'Toggle notifications on and adjust settings as desired',
  },
  close: { id: 'settings.close', defaultMessage: 'Close' },
});

const LANGUAGE_OPTIONS: Array<{ value: LanguageSetting; message: keyof typeof i18n }> = [
  { value: 'system', message: 'languageSystem' },
  { value: 'en', message: 'languageEnglish' },
  { value: 'es', message: 'languageSpanish' },
  { value: 'fr', message: 'languageFrench' },
  { value: 'de', message: 'languageGerman' },
  { value: 'it', message: 'languageItalian' },
  { value: 'pt', message: 'languagePortuguese' },
  { value: 'id', message: 'languageIndonesian' },
  { value: 'ms', message: 'languageMalay' },
  { value: 'vi', message: 'languageVietnamese' },
  { value: 'hi', message: 'languageHindi' },
  { value: 'ja', message: 'languageJapanese' },
  { value: 'ko', message: 'languageKorean' },
  { value: 'ru', message: 'languageRussian' },
  { value: 'tr', message: 'languageTurkish' },
  { value: 'zh-CN', message: 'languageChineseSimplified' },
  { value: 'zh-TW', message: 'languageChineseTraditional' },
];

export default function GeneralSettingsSection() {
  const intl = useIntl();
  const updates = useAppUpdates();
  const [updateOpen, setUpdateOpen] = useState(false);
  const [updateError, setUpdateError] = useState<'checkFailed' | 'saveFailed' | null>(null);
  const [menuBarIconEnabled, setMenuBarIconEnabled] = useState(true);
  const [wakelockEnabled, setWakelockEnabled] = useState(false);
  const [telemetryEnabled, setTelemetryEnabled] = useState<boolean>();
  const [telemetryError, setTelemetryError] = useState(false);
  const [notificationsEnabled, setNotificationsEnabled] = useState(true);
  const [showNotificationModal, setShowNotificationModal] = useState(false);
  const [language, setLanguage] = useState<LanguageSetting>('system');
  const [nativeExecution, setNativeExecution] = useState<NativeExecutionMode>('auto');
  const [nativeExecutionError, setNativeExecutionError] = useState(false);
  const [uiPrefs, setUiPrefs] = useState(getUiAppearancePreferences);

  useEffect(() => {
    const unsubscribe = subscribeUiAppearancePreferences(setUiPrefs);
    void hydrateUiAppearancePreferences();
    return unsubscribe;
  }, []);

  useEffect(() => {
    window.electron.getSetting('language').then((value) => setLanguage(value ?? 'system'));
    window.electron
      .getSetting('native_execution_mode')
      .then((value) => setNativeExecution(value === 'inline' ? 'inline' : 'auto'))
      .catch(() => setNativeExecutionError(true));
  }, []);

  useEffect(() => {
    window.electron.getTelemetryEnabled?.()
      .then(value => setTelemetryEnabled(value === true))
      .catch(() => setTelemetryError(true));
    window.electron.getMenuBarIconState().then((enabled) => {
      setMenuBarIconEnabled(enabled);
    });
    window.electron.getWakelockState().then((enabled) => {
      setWakelockEnabled(enabled);
    });
    window.electron.getSetting('enableNotifications').then((enabled) => {
      setNotificationsEnabled(enabled ?? true);
    });
  }, []);

  const handleMenuBarIconToggle = async () => {
    const newState = !menuBarIconEnabled;
    const success = await window.electron.setMenuBarIcon(newState);
    if (success) {
      setMenuBarIconEnabled(newState);
      trackSettingToggled('menu_bar_icon', newState);
    }
  };

  const handleWakelockToggle = async () => {
    const newState = !wakelockEnabled;
    const success = await window.electron.setWakelock(newState);
    if (success) {
      setWakelockEnabled(newState);
      trackSettingToggled('prevent_sleep', newState);
    }
  };

  const handleTelemetryToggle = async (checked: boolean) => {
    try {
      await window.electron.setTelemetryEnabled(checked);
      setTelemetryEnabled(checked);
      setTelemetryError(false);
      void acpUpsertConfig('telemetry_enabled', checked).catch(() => {});
    } catch {
      setTelemetryError(true);
    }
  };

  const handleNotificationsToggle = async (checked: boolean) => {
    setNotificationsEnabled(checked);
    await window.electron.setSetting('enableNotifications', checked);
    trackSettingToggled('task_notifications', checked);
  };

  const handleLanguageChange = async (value: string) => {
    const nextLanguage = LANGUAGE_OPTIONS.find((option) => option.value === value)?.value;
    if (!nextLanguage || nextLanguage === language) {
      return;
    }

    setLanguage(nextLanguage);
    try {
      await window.electron.setSetting('language', nextLanguage);
      window.electron.reloadApp();
    } catch (error) {
      console.error('Failed to update language setting:', error);
      setLanguage(language);
    }
  };

  const handleNativeExecutionChange = async (value: string) => {
    if (value !== 'auto' && value !== 'inline') return;
    try {
      await window.electron.setSetting('native_execution_mode', value);
      setNativeExecution(value);
      setNativeExecutionError(false);
    } catch {
      setNativeExecutionError(true);
    }
  };

  const selectedLanguage =
    LANGUAGE_OPTIONS.find((option) => option.value === language) ?? LANGUAGE_OPTIONS[0];

  const updateStatus = () => {
    if (updateError) return intl.formatMessage(i18n[updateError]);
    if (updates?.manualCheckError) return intl.formatMessage(i18n.checkFailed);
    if (updates?.updateAvailable && updates.release) {
      return (
        <UpdateNotificationPopover
          release={updates.release}
          open={updateOpen}
          onOpenChange={setUpdateOpen}
        />
      );
    }
    if (!updates?.checking && updates?.checkedAt != null) return intl.formatMessage(i18n.upToDate);
    return null;
  };

  return (
    <div className="space-y-4 pb-4" data-testid="general-settings-section">
      {/* 1. Language & Region */}
      <Card>
        <CardHeader className="pb-0">
          <CardTitle className="font-medium">
            {intl.formatMessage(i18n.languageRegionTitle)}
          </CardTitle>
        </CardHeader>
        <CardContent className="px-4 pt-2">
          <div className="flex flex-wrap items-center justify-between gap-4 py-1">
            <div>
              <h3 className="text-sm font-medium text-text-primary">
                {intl.formatMessage(i18n.languageTitle)}
              </h3>
            </div>
            <DropdownMenu>
              <DropdownMenuTrigger
                aria-label={intl.formatMessage(i18n.languageTitle)}
                data-testid="language-selector"
                className="flex w-[240px] items-center justify-between gap-2 rounded-xl border border-border-primary bg-surface-raised px-3 py-2 text-sm text-text-primary transition-colors hover:border-border-tertiary focus-visible:outline-none focus-visible:ring-1 focus-visible:ring-accent"
              >
                <span className="truncate">
                  {intl.formatMessage(i18n[selectedLanguage.message])}
                </span>
                <ChevronDown className="h-4 w-4 shrink-0 text-text-secondary" />
              </DropdownMenuTrigger>
              <DropdownMenuContent align="end" className="w-[240px]">
                <DropdownMenuRadioGroup value={language} onValueChange={handleLanguageChange}>
                  {LANGUAGE_OPTIONS.map((option) => (
                    <DropdownMenuRadioItem key={option.value} value={option.value}>
                      {intl.formatMessage(i18n[option.message])}
                    </DropdownMenuRadioItem>
                  ))}
                </DropdownMenuRadioGroup>
              </DropdownMenuContent>
            </DropdownMenu>
          </div>
        </CardContent>
      </Card>

      {/* 2. Notifications & Sound */}
      <Card>
        <CardHeader className="pb-0">
          <CardTitle className="font-medium">
            {intl.formatMessage(i18n.notificationsCardTitle)}
          </CardTitle>
        </CardHeader>
        <CardContent className="divide-y divide-border-primary px-4 pt-2">
          <div className="flex items-center justify-between gap-4 py-3 first:pt-1 last:pb-1">
            <div>
              <h3 className="text-sm font-medium text-text-primary">
                {intl.formatMessage(i18n.notifications)}
              </h3>
              <p className="mt-0.5 max-w-md text-xs leading-relaxed text-text-secondary">
                {intl.formatMessage(i18n.notificationsDesc, {
                  link: (
                    <button
                      type="button"
                      className="text-accent-strong underline underline-offset-2 hover:opacity-80"
                      onClick={() => setShowNotificationModal(true)}
                    >
                      {intl.formatMessage(i18n.configGuide)}
                    </button>
                  ),
                })}
              </p>
            </div>
            <div className="flex shrink-0 items-center">
              <Button
                className="flex items-center justify-center gap-2 rounded-xl"
                variant="secondary"
                size="sm"
                onClick={async () => {
                  try {
                    await window.electron.openNotificationsSettings();
                  } catch (error) {
                    console.error('Failed to open notification settings:', error);
                  }
                }}
              >
                <Settings />
                {intl.formatMessage(i18n.openSettings)}
              </Button>
            </div>
          </div>

          <div className="flex items-center justify-between gap-4 py-3 first:pt-1 last:pb-1">
            <div>
              <h3 className="text-sm font-medium text-text-primary">
                {intl.formatMessage(i18n.taskNotifications)}
              </h3>
              <p className="mt-0.5 max-w-md text-xs leading-relaxed text-text-secondary">
                {intl.formatMessage(i18n.taskNotificationsDesc)}
              </p>
            </div>
            <div className="flex shrink-0 items-center">
              <Switch
                checked={notificationsEnabled}
                onCheckedChange={handleNotificationsToggle}
                variant="mono"
              />
            </div>
          </div>

          {/* Completion Sound */}
          <div className="flex flex-wrap items-center justify-between gap-4 py-3 first:pt-1 last:pb-1">
            <div>
              <h3 className="text-sm font-medium text-text-primary">
                {intl.formatMessage(i18n.completionSoundTitle)}
              </h3>
              <p className="mt-0.5 max-w-md text-xs leading-relaxed text-text-secondary">
                {intl.formatMessage(i18n.completionSoundDesc)}
              </p>
            </div>
            <div className="flex shrink-0 flex-wrap items-center gap-2">
              <div
                role="radiogroup"
                aria-label={intl.formatMessage(i18n.completionSoundTitle)}
                className="inline-flex gap-0.5 rounded-xl border border-border-primary bg-background-secondary p-0.5"
              >
                {(
                  [
                    ['off', i18n.completionSoundOff],
                    ['background_only', i18n.completionSoundBackground],
                    ['always', i18n.completionSoundAlways],
                  ] as const
                ).map(([mode, msg]) => {
                  const active = uiPrefs.completionSoundMode === mode;
                  return (
                    <button
                      key={mode}
                      type="button"
                      role="radio"
                      aria-checked={active}
                      data-testid={`completion-sound-${mode}`}
                      onClick={() =>
                        void updateUiAppearancePreference(
                          'completionSoundMode',
                          mode as CompletionSoundMode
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
              <Button
                type="button"
                variant="secondary"
                size="sm"
                data-testid="completion-sound-preview-button"
                className="h-7 gap-1.5 rounded-lg px-2.5 text-xs"
                onClick={() => void playTactileCompletionChime({ preview: true })}
              >
                <Volume2 className="h-3.5 w-3.5" strokeWidth={1.75} aria-hidden="true" />
                {intl.formatMessage(i18n.completionSoundPreview)}
              </Button>
            </div>
          </div>

          {/* Toast Duration */}
          <div className="flex flex-wrap items-center justify-between gap-4 py-3 first:pt-1 last:pb-1">
            <div>
              <h3 className="text-sm font-medium text-text-primary">
                {intl.formatMessage(i18n.toastDurationTitle)}
              </h3>
              <p className="mt-0.5 max-w-md text-xs leading-relaxed text-text-secondary">
                {intl.formatMessage(i18n.toastDurationDesc)}
              </p>
            </div>
            <div
              role="radiogroup"
              aria-label={intl.formatMessage(i18n.toastDurationTitle)}
              className="inline-flex shrink-0 gap-0.5 rounded-xl border border-border-primary bg-background-secondary p-0.5"
            >
              {(
                [
                  ['3s', i18n.toastDuration3s],
                  ['5s', i18n.toastDuration5s],
                  ['manual', i18n.toastDurationManual],
                ] as const
              ).map(([mode, msg]) => {
                const active = uiPrefs.toastDurationMode === mode;
                return (
                  <button
                    key={mode}
                    type="button"
                    role="radio"
                    aria-checked={active}
                    data-testid={`toast-duration-${mode}`}
                    onClick={() =>
                      void updateUiAppearancePreference(
                        'toastDurationMode',
                        mode as ToastDurationMode
                      )
                    }
                    className={`rounded-lg px-2.5 py-1 text-xs tabular-nums transition-colors ${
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

          {/* Toast Quiet Mode */}
          <div className="flex items-center justify-between gap-4 py-3 first:pt-1 last:pb-1">
            <div>
              <h3 className="text-sm font-medium text-text-primary">
                {intl.formatMessage(i18n.toastQuietTitle)}
              </h3>
              <p className="mt-0.5 max-w-md text-xs leading-relaxed text-text-secondary">
                {intl.formatMessage(i18n.toastQuietDesc)}
              </p>
            </div>
            <div className="flex shrink-0 items-center">
              <Switch
                aria-label={intl.formatMessage(i18n.toastQuietTitle)}
                data-testid="toast-quiet-mode-switch"
                checked={uiPrefs.toastQuietMode}
                onCheckedChange={(checked) =>
                  void updateUiAppearancePreference('toastQuietMode', checked)
                }
                variant="mono"
              />
            </div>
          </div>
        </CardContent>
      </Card>

      {/* 3. System & Runtime Policy */}
      <Card>
        <CardHeader className="pb-0">
          <CardTitle className="font-medium">
            {intl.formatMessage(i18n.systemPolicyTitle)}
          </CardTitle>
        </CardHeader>
        <CardContent className="divide-y divide-border-primary px-4 pt-2">
          <div className="flex items-center justify-between gap-4 py-3 first:pt-1 last:pb-1">
            <div>
              <h3 className="text-sm font-medium text-text-primary">
                {intl.formatMessage(i18n.preventSleep)}
              </h3>
              <p className="mt-0.5 max-w-md text-xs leading-relaxed text-text-secondary">
                {intl.formatMessage(i18n.preventSleepDesc)}
              </p>
            </div>
            <div className="flex shrink-0 items-center">
              <Switch
                checked={wakelockEnabled}
                onCheckedChange={handleWakelockToggle}
                variant="mono"
              />
            </div>
          </div>

          <div className="flex items-center justify-between gap-4 py-3 first:pt-1 last:pb-1">
            <div>
              <h3 className="text-sm font-medium text-text-primary">
                {intl.formatMessage(i18n.menuBarIcon)}
              </h3>
              <p className="mt-0.5 max-w-md text-xs leading-relaxed text-text-secondary">
                {intl.formatMessage(i18n.menuBarIconDesc)}
              </p>
            </div>
            <div className="flex shrink-0 items-center">
              <Switch
                checked={menuBarIconEnabled}
                onCheckedChange={handleMenuBarIconToggle}
                variant="mono"
              />
            </div>
          </div>

          <div className="flex items-center justify-between gap-4 py-3 first:pt-1 last:pb-1">
            <div>
              <h3 className="text-sm font-medium text-text-primary">
                {intl.formatMessage(i18n.telemetry)}
              </h3>
              <p className="mt-0.5 max-w-md text-xs leading-relaxed text-text-secondary">
                {intl.formatMessage(i18n.telemetryDesc)}
              </p>
              {telemetryError && <p role="alert">{intl.formatMessage(i18n.saveFailed)}</p>}
            </div>
            <Switch
              aria-label={intl.formatMessage(i18n.telemetry)}
              checked={telemetryEnabled ?? false}
              disabled={telemetryEnabled === undefined}
              onCheckedChange={handleTelemetryToggle}
              variant="mono"
            />
          </div>

          <div className="flex flex-wrap items-center justify-between gap-4 py-3 first:pt-1 last:pb-1">
            <div>
              <h3 className="text-sm font-medium text-text-primary">
                {intl.formatMessage(i18n.nativeExecution)}
              </h3>
              <p className="mt-0.5 max-w-md text-xs leading-relaxed text-text-secondary">
                {intl.formatMessage(i18n.nativeExecutionDescription)}
              </p>
              {nativeExecutionError && (
                <p className="mt-1.5 text-xs text-text-danger" role="alert">
                  {intl.formatMessage(i18n.nativeSaveError)}
                </p>
              )}
            </div>
            <DropdownMenu>
              <DropdownMenuTrigger
                aria-label={intl.formatMessage(i18n.nativeExecution)}
                className="flex w-[220px] items-center justify-between gap-2 rounded-xl border border-border-primary bg-surface-raised px-3 py-2 text-sm text-text-primary transition-colors hover:border-border-tertiary focus-visible:outline-none focus-visible:ring-1 focus-visible:ring-accent"
              >
                <span className="truncate">
                  {intl.formatMessage(
                    nativeExecution === 'inline' ? i18n.nativeInline : i18n.nativeAuto
                  )}
                </span>
                <ChevronDown className="h-4 w-4 shrink-0 text-text-secondary" />
              </DropdownMenuTrigger>
              <DropdownMenuContent align="end" className="w-[220px]">
                <DropdownMenuRadioGroup
                  value={nativeExecution}
                  onValueChange={handleNativeExecutionChange}
                >
                  <DropdownMenuRadioItem value="auto">
                    {intl.formatMessage(i18n.nativeAuto)}
                  </DropdownMenuRadioItem>
                  <DropdownMenuRadioItem value="inline">
                    {intl.formatMessage(i18n.nativeInline)}
                  </DropdownMenuRadioItem>
                </DropdownMenuRadioGroup>
              </DropdownMenuContent>
            </DropdownMenu>
          </div>

          <div className="py-1 first:pt-0 last:pb-0">
            <SpellcheckToggle />
          </div>
        </CardContent>
      </Card>

      {/* 4. About & Support */}
      <Card>
        <CardHeader className="pb-0">
          <CardTitle className="font-medium">
            {intl.formatMessage(i18n.aboutSupportTitle)}
          </CardTitle>
        </CardHeader>
        <CardContent className="space-y-4 px-4 pt-3">
          <div className="flex flex-wrap items-center gap-3">
            <TianixMark className="h-8 w-8 shrink-0" />
            <span className="font-mono text-lg font-medium tracking-tight tabular-nums text-text-primary">
              {`PartiCraft ${getRendererAppVersionTag()}`}
            </span>
            <div className="ml-auto flex items-center gap-3">
              <span role="status" className="text-xs text-text-secondary">
                {updateStatus()}
              </span>
              <Button
                type="button"
                variant="secondary"
                size="sm"
                disabled={!updates || updates.checking}
                onClick={() => {
                  setUpdateError(null);
                  void window.electron.updates
                    .check()
                    .then((result) => {
                      if (result.updateAvailable && result.release && !result.manualCheckError) {
                        setUpdateOpen(true);
                      }
                    })
                    .catch(() => setUpdateError('checkFailed'));
                }}
              >
                <RefreshCw aria-hidden="true" className={updates?.checking ? 'animate-spin' : ''} />
                {intl.formatMessage(i18n.checkUpdates)}
              </Button>
            </div>
          </div>
          <div className="flex items-center justify-between gap-4">
            <h3 className="text-sm font-medium text-text-primary">
              {intl.formatMessage(i18n.autoCheck)}
            </h3>
            <Switch
              aria-label={intl.formatMessage(i18n.autoCheck)}
              variant="mono"
              disabled={!updates}
              checked={updates?.autoCheckUpdates ?? true}
              onCheckedChange={(checked) => {
                setUpdateError(null);
                void window.electron.updates
                  .setAutoCheck(checked)
                  .catch(() => setUpdateError('saveFailed'));
              }}
            />
          </div>
          <div className="flex flex-wrap items-center gap-2.5">
            <Button
              onClick={() => {
                void window.electron.openTianixResource('logs');
              }}
              variant="secondary"
              size="sm"
              className="rounded-xl"
            >
              {intl.formatMessage(i18n.reportBug)}
            </Button>
            <Button
              onClick={() => {
                void window.electron.openTianixResource('help');
              }}
              variant="secondary"
              size="sm"
              className="rounded-xl"
            >
              {intl.formatMessage(i18n.requestFeature)}
            </Button>
          </div>
        </CardContent>
      </Card>

      {/* Notification Instructions Modal */}
      <Dialog
        open={showNotificationModal}
        onOpenChange={(open) => !open && setShowNotificationModal(false)}
      >
        <DialogContent className="sm:max-w-[500px]">
          <DialogHeader>
            <DialogTitle className="flex items-center gap-2">
              <Settings className="text-iconStandard" size={24} />
              {intl.formatMessage(i18n.notificationsModalTitle)}
            </DialogTitle>
          </DialogHeader>

          <div className="py-4">
            <div className="space-y-4">
              <p>{intl.formatMessage(i18n.notificationsWinInstructions)}</p>
              <ol className="list-decimal space-y-2 pl-5">
                <li>{intl.formatMessage(i18n.notificationsWinStep1)}</li>
                <li>{intl.formatMessage(i18n.notificationsWinStep2)}</li>
                <li>{intl.formatMessage(i18n.notificationsWinStep3)}</li>
                <li>{intl.formatMessage(i18n.notificationsWinStep4)}</li>
              </ol>
            </div>
          </div>

          <DialogFooter>
            <Button variant="outline" onClick={() => setShowNotificationModal(false)}>
              {intl.formatMessage(i18n.close)}
            </Button>
          </DialogFooter>
        </DialogContent>
      </Dialog>
    </div>
  );
}
