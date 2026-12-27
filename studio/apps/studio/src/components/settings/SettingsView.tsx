import { useEffect, useRef, useState } from 'react';
import {
  Cpu,
  HardDrive,
  Keyboard,
  MessageSquare,
  Palette,
  SlidersHorizontal,
  Sparkles,
} from 'lucide-react';
import { ScrollArea } from '../ui/scroll-area';
import { Tabs, TabsContent, TabsList, TabsTrigger } from '../ui/tabs';
import { View, ViewOptions } from '../../utils/navigationUtils';
import GeneralSettingsSection from './general/GeneralSettingsSection';
import AppearanceSettingsSection from './appearance/AppearanceSettingsSection';
import ModelsSection from './models/ModelsSection';
import { ComputeEnvironmentSettings } from './compute/ComputeEnvironmentSettings';
import ChatSettingsSection from './chat/ChatSettingsSection';
import KeyboardShortcutsSection from './keyboard/KeyboardShortcutsSection';
import LocalInferenceSection from './localInference/LocalInferenceSection';
import type { ExtensionConfig } from '../../types/extensions';
import { trackSettingsTabViewed } from '../../utils/analytics';
import { useFeatures } from '../../contexts/FeaturesContext';
import { defineMessages, useIntl } from '../../i18n';
import BackButton from '../ui/BackButton';
import { useNavigationContext } from '../Layout/NavigationContext';

const i18n = defineMessages({
  title: {
    id: 'settingsView.title',
    defaultMessage: 'Settings',
  },
  tabGeneral: {
    id: 'settingsView.tabGeneral',
    defaultMessage: 'General',
  },
  tabAppearance: {
    id: 'settingsView.tabAppearance',
    defaultMessage: 'Appearance',
  },
  tabModels: {
    id: 'settingsView.tabModels',
    defaultMessage: 'Models & Services',
  },
  tabLocalInference: {
    id: 'settingsView.tabLocalInference',
    defaultMessage: 'Local Inference',
  },
  tabChat: {
    id: 'settingsView.tabChat',
    defaultMessage: 'Chat & Agent',
  },
  tabCompute: {
    id: 'settingsView.tabCompute',
    defaultMessage: 'Computing environment',
  },
  tabKeyboard: {
    id: 'settingsView.tabKeyboard',
    defaultMessage: 'Keyboard',
  },
});

const settingsTabClass =
  'relative w-full h-[2.125rem] justify-start gap-2.5 rounded-[10px] px-3 text-sm text-text-primary transition-colors hover:bg-background-tertiary/65 hover:text-text-primary data-[state=active]:bg-background-tertiary data-[state=active]:text-text-primary data-[state=active]:font-medium [&[data-state=active]_svg]:text-accent dark:[&[data-state=active]_svg]:text-accent-strong';

export type SettingsViewOptions = {
  deepLinkConfig?: ExtensionConfig;
  showEnvVars?: boolean;
  section?: string;
};

export default function SettingsView({
  onClose,
  setView,
  viewOptions,
}: {
  onClose: () => void;
  setView: (view: View, viewOptions?: ViewOptions) => void;
  viewOptions: SettingsViewOptions;
}) {
  const [activeTab, setActiveTab] = useState('general');
  const hasTrackedInitialTab = useRef(false);
  const { localInference } = useFeatures();
  const { navWidth } = useNavigationContext();
  const intl = useIntl();

  const activeTabTitle = {
    general: intl.formatMessage(i18n.tabGeneral),
    appearance: intl.formatMessage(i18n.tabAppearance),
    models: intl.formatMessage(i18n.tabModels),
    'local-inference': intl.formatMessage(i18n.tabLocalInference),
    chat: intl.formatMessage(i18n.tabChat),
    compute: intl.formatMessage(i18n.tabCompute),
    keyboard: intl.formatMessage(i18n.tabKeyboard),
  }[activeTab];

  const handleTabChange = (tab: string) => {
    setActiveTab(tab);
    trackSettingsTabViewed(tab);
  };

  // Determine initial tab based on section deep-link prop
  useEffect(() => {
    if (viewOptions.section) {
      const sectionToTab: Record<string, string> = {
        general: 'general',
        app: 'general',
        update: 'general',
        appearance: 'appearance',
        styles: 'appearance',
        models: 'models',
        auth: 'models',
        'local-inference': 'local-inference',
        chat: 'chat',
        modes: 'chat',
        tools: 'chat',
        sharing: 'chat',
        agent: 'chat',
        compute: 'compute',
        keyboard: 'keyboard',
      };

      const targetTab = sectionToTab[viewOptions.section];
      if (targetTab && (targetTab !== 'local-inference' || localInference)) {
        setActiveTab(targetTab);
      }
    }
  }, [viewOptions.section, localInference]);

  // Reset active tab if local-inference becomes unavailable
  useEffect(() => {
    if (!localInference && activeTab === 'local-inference') {
      setActiveTab('general');
    }
  }, [localInference, activeTab]);

  useEffect(() => {
    if (!hasTrackedInitialTab.current) {
      trackSettingsTabViewed(activeTab);
      hasTrackedInitialTab.current = true;
    }
  }, [activeTab]);

  useEffect(() => {
    const handleKeyDown = (event: KeyboardEvent) => {
      if (event.key === 'Escape' && !event.defaultPrevented) {
        onClose();
      }
    };

    document.addEventListener('keydown', handleKeyDown);

    return () => {
      document.removeEventListener('keydown', handleKeyDown);
    };
  }, [onClose]);

  return (
    <div className="pc-app-shell absolute inset-0 animate-fade-in bg-background-secondary">
      <Tabs
        value={activeTab}
        onValueChange={handleTabChange}
        orientation="vertical"
        className="h-full min-h-0 w-full flex-row rounded-none pb-2 pr-2"
      >
        <div className="h-full flex-shrink-0 px-2 pb-2 pt-0" style={{ width: navWidth }}>
          <aside
            aria-label={intl.formatMessage(i18n.title)}
            className="pc-pane flex h-full w-full flex-col overflow-hidden"
          >
            <div className="h-[36px] flex-shrink-0 no-drag" />
            <div className="px-1">
              <BackButton
                onClick={onClose}
                variant="ghost"
                className="mb-3 h-[2.125rem] w-full justify-start rounded-[10px] px-3 text-sm font-medium text-text-primary hover:bg-background-tertiary/65"
              />
            </div>
            <div className="pc-kicker px-4 pb-1.5">{intl.formatMessage(i18n.title)}</div>
            <TabsList className="w-full flex-col items-stretch gap-0.5 bg-transparent px-1 py-0">
              <TabsTrigger
                value="general"
                className={settingsTabClass}
                data-testid="settings-general-tab"
              >
                <SlidersHorizontal className="h-4 w-4" strokeWidth={1.75} />
                {intl.formatMessage(i18n.tabGeneral)}
              </TabsTrigger>
              <TabsTrigger
                value="appearance"
                className={settingsTabClass}
                data-testid="settings-appearance-tab"
              >
                <Palette className="h-4 w-4" strokeWidth={1.75} />
                {intl.formatMessage(i18n.tabAppearance)}
              </TabsTrigger>
              <TabsTrigger
                value="models"
                className={settingsTabClass}
                data-testid="settings-models-tab"
              >
                <Sparkles className="h-4 w-4" strokeWidth={1.75} />
                {intl.formatMessage(i18n.tabModels)}
              </TabsTrigger>
              {localInference && (
                <TabsTrigger
                  value="local-inference"
                  className={settingsTabClass}
                  data-testid="settings-local-inference-tab"
                >
                  <HardDrive className="h-4 w-4" strokeWidth={1.75} />
                  {intl.formatMessage(i18n.tabLocalInference)}
                </TabsTrigger>
              )}
              <TabsTrigger
                value="chat"
                className={settingsTabClass}
                data-testid="settings-chat-tab"
              >
                <MessageSquare className="h-4 w-4" strokeWidth={1.75} />
                {intl.formatMessage(i18n.tabChat)}
              </TabsTrigger>
              <TabsTrigger
                value="compute"
                className={settingsTabClass}
                data-testid="settings-compute-tab"
              >
                <Cpu className="h-4 w-4" strokeWidth={1.75} />
                {intl.formatMessage(i18n.tabCompute)}
              </TabsTrigger>
              <TabsTrigger
                value="keyboard"
                className={settingsTabClass}
                data-testid="settings-keyboard-tab"
              >
                <Keyboard className="h-4 w-4" strokeWidth={1.75} />
                {intl.formatMessage(i18n.tabKeyboard)}
              </TabsTrigger>
            </TabsList>
          </aside>
        </div>

        <main className="pc-inset-sheet ml-1 flex min-w-0 flex-1 flex-col overflow-hidden rounded-[18px]">
          <div className="border-b border-border-primary/50 px-10 pb-5 pt-10">
            <div className="mx-auto max-w-4xl">
              <h1 className="text-xl font-semibold tracking-tight text-text-primary">
                {activeTabTitle}
              </h1>
            </div>
          </div>

          <ScrollArea className="min-h-0 flex-1 px-10">
            <div className="mx-auto max-w-4xl py-6 pb-12">
              <TabsContent
                value="general"
                className="mt-0 focus-visible:outline-none focus-visible:ring-0"
              >
                <GeneralSettingsSection />
              </TabsContent>

              <TabsContent
                value="appearance"
                className="mt-0 focus-visible:outline-none focus-visible:ring-0"
              >
                <AppearanceSettingsSection />
              </TabsContent>

              <TabsContent
                value="models"
                className="mt-0 focus-visible:outline-none focus-visible:ring-0"
              >
                <ModelsSection setView={setView} />
              </TabsContent>

              {localInference && (
                <TabsContent
                  value="local-inference"
                  className="mt-0 focus-visible:outline-none focus-visible:ring-0"
                >
                  <LocalInferenceSection />
                </TabsContent>
              )}

              <TabsContent
                value="chat"
                className="mt-0 focus-visible:outline-none focus-visible:ring-0"
              >
                <ChatSettingsSection />
              </TabsContent>

              <TabsContent
                value="compute"
                className="mt-0 focus-visible:outline-none focus-visible:ring-0"
              >
                <ComputeEnvironmentSettings />
              </TabsContent>

              <TabsContent
                value="keyboard"
                className="mt-0 focus-visible:outline-none focus-visible:ring-0"
              >
                <KeyboardShortcutsSection />
              </TabsContent>
            </div>
          </ScrollArea>
        </main>
      </Tabs>
    </div>
  );
}
