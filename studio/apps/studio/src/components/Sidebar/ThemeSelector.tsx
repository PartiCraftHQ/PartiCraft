import React from 'react';
import { Check } from 'lucide-react';
import { useTheme, type ThemePreference } from '../../contexts/ThemeContext';
import { defineMessages, useIntl } from '../../i18n';

const i18n = defineMessages({
  theme: {
    id: 'themeSelector.theme',
    defaultMessage: 'Theme',
  },
  light: {
    id: 'themeSelector.light',
    defaultMessage: 'Light',
  },
  paper: {
    id: 'themeSelector.paper',
    defaultMessage: 'Warm',
  },
  slate: {
    id: 'themeSelector.slate',
    defaultMessage: 'Slate',
  },
  dark: {
    id: 'themeSelector.dark',
    defaultMessage: 'Dark',
  },
  system: {
    id: 'themeSelector.system',
    defaultMessage: 'System',
  },
});

interface ThemeSwatchOption {
  id: ThemePreference;
  testId: string;
  labelKey: 'light' | 'paper' | 'slate' | 'dark' | 'system';
  canvas?: string;
  sidebar?: string;
  line?: string;
  lineMuted?: string;
  accent?: string;
  border?: string;
}

const THEME_OPTIONS: readonly ThemeSwatchOption[] = [
  {
    id: 'light',
    testId: 'light-mode-button',
    labelKey: 'light',
    canvas: '#ffffff',
    sidebar: '#eceef3',
    line: '#cfd5e2',
    lineMuted: '#e3e7f0',
    accent: '#245bb5',
    border: 'rgba(15, 23, 42, 0.12)',
  },
  {
    id: 'paper',
    testId: 'paper-mode-button',
    labelKey: 'paper',
    canvas: '#faf8f3',
    sidebar: '#e8e3d7',
    line: '#cfc7b7',
    lineMuted: '#e3ddd0',
    accent: '#24574a',
    border: 'rgba(29, 28, 25, 0.13)',
  },
  {
    id: 'slate',
    testId: 'slate-mode-button',
    labelKey: 'slate',
    canvas: '#171a1f',
    sidebar: '#101216',
    line: '#3a4252',
    lineMuted: '#272d38',
    accent: '#4c7391',
    border: 'rgba(255, 255, 255, 0.12)',
  },
  {
    id: 'dark',
    testId: 'dark-mode-button',
    labelKey: 'dark',
    canvas: '#1b1d22',
    sidebar: '#121316',
    line: '#3e4350',
    lineMuted: '#2b2f3a',
    accent: '#6e84a3',
    border: 'rgba(255, 255, 255, 0.12)',
  },
  {
    id: 'system',
    testId: 'system-mode-button',
    labelKey: 'system',
  },
];

interface ThemeSelectorProps {
  className?: string;
  hideTitle?: boolean;
  horizontal?: boolean;
}

function ThemeMiniWindow({ option }: { option: ThemeSwatchOption }) {
  if (option.id === 'system') {
    return (
      <div
        aria-hidden="true"
        className="relative flex h-[48px] w-full overflow-hidden rounded-[8px] border border-border-secondary/70"
      >
        {/* Left half: Light miniature preview */}
        <div className="flex h-full w-1/2 bg-[#eceef3] p-1 pr-0">
          <div className="mr-1 flex w-2.5 flex-col gap-0.5 pt-0.5">
            <span className="h-1 w-full rounded-full bg-[#c9d0de]" />
            <span className="h-1 w-2 rounded-full bg-[#d7dce6]" />
            <span className="h-1 w-2.5 rounded-full bg-[#d7dce6]" />
          </div>
          <div className="flex flex-1 flex-col justify-between rounded-l-[6px] bg-[#ffffff] p-1 shadow-xs">
            <div className="space-y-0.5">
              <span className="block h-1 w-6 rounded-full bg-[#cfd5e2]" />
              <span className="block h-1 w-4 rounded-full bg-[#e3e7f0]" />
            </div>
            <span className="h-1.5 w-1.5 rounded-full bg-[#245bb5]" />
          </div>
        </div>
        {/* Right half: Dark miniature preview */}
        <div className="flex h-full w-1/2 bg-[#121316] p-1 pl-0">
          <div className="flex flex-1 flex-col justify-between rounded-r-[6px] bg-[#1b1d22] p-1">
            <div className="space-y-0.5">
              <span className="block h-1 w-6 rounded-full bg-[#3e4350]" />
              <span className="block h-1 w-4 rounded-full bg-[#2b2f3a]" />
            </div>
            <span className="ml-auto h-1.5 w-1.5 rounded-full bg-[#6e84a3]" />
          </div>
        </div>
        <span className="pointer-events-none absolute inset-y-0 left-1/2 w-px -translate-x-1/2 bg-border-secondary/60" />
      </div>
    );
  }

  return (
    <div
      aria-hidden="true"
      className="flex h-[48px] w-full overflow-hidden rounded-[8px] border p-1"
      style={{
        backgroundColor: option.sidebar,
        borderColor: option.border,
      }}
    >
      {/* Miniature sidebar strip */}
      <div className="mr-1 flex w-3.5 shrink-0 flex-col justify-between py-0.5">
        <div className="space-y-0.5">
          <span
            className="block h-1 w-full rounded-full opacity-90"
            style={{ backgroundColor: option.line }}
          />
          <span
            className="block h-1 w-2.5 rounded-full opacity-75"
            style={{ backgroundColor: option.lineMuted }}
          />
          <span
            className="block h-1 w-3 rounded-full opacity-75"
            style={{ backgroundColor: option.lineMuted }}
          />
        </div>
        <span
          className="block h-1.5 w-1.5 rounded-full"
          style={{ backgroundColor: option.accent }}
        />
      </div>
      {/* Miniature inset rounded sheet */}
      <div
        className="flex flex-1 flex-col justify-between rounded-[6px] p-1 shadow-xs"
        style={{ backgroundColor: option.canvas }}
      >
        <div className="space-y-0.5">
          <span
            className="block h-1 w-3/4 rounded-full"
            style={{ backgroundColor: option.line }}
          />
          <span
            className="block h-1 w-1/2 rounded-full"
            style={{ backgroundColor: option.lineMuted }}
          />
        </div>
        <div className="flex items-center justify-end gap-1">
          <span
            className="block h-1.5 w-4 rounded-full opacity-90"
            style={{ backgroundColor: option.accent }}
          />
        </div>
      </div>
    </div>
  );
}

const ThemeSelector: React.FC<ThemeSelectorProps> = ({
  className = '',
  hideTitle = false,
  horizontal = false,
}) => {
  const intl = useIntl();
  const { userThemePreference, setUserThemePreference } = useTheme();

  return (
    <div className={`${!horizontal ? 'px-1 py-2 space-y-2' : ''} ${className}`}>
      {!hideTitle && (
        <div className="px-1 text-xs font-medium text-text-secondary">
          {intl.formatMessage(i18n.theme)}
        </div>
      )}
      <div
        role="radiogroup"
        aria-label={intl.formatMessage(i18n.theme)}
        data-testid="theme-card-grid"
        className={`grid ${horizontal ? 'grid-cols-5 gap-2' : 'grid-cols-2 gap-2.5'}`}
      >
        {THEME_OPTIONS.map((option) => {
          const active = userThemePreference === option.id;
          return (
            <button
              key={option.id}
              type="button"
              data-testid={option.testId}
              role="radio"
              aria-checked={active}
              onClick={() => setUserThemePreference(option.id)}
              className={`group relative flex min-w-0 flex-col gap-1.5 rounded-xl border p-1.5 text-left transition-all outline-none focus-visible:ring-2 focus-visible:ring-accent ${
                active
                  ? 'border-accent bg-accent-soft/60 ring-2 ring-accent/25'
                  : 'border-border-primary/80 bg-background-secondary/45 hover:border-border-tertiary hover:bg-background-secondary/80'
              }`}
            >
              <ThemeMiniWindow option={option} />
              <div className="flex items-center justify-center gap-1 px-0.5 pb-0.5">
                <span
                  className={`truncate whitespace-nowrap text-xs leading-[1.45] transition-colors ${
                    active
                      ? 'font-semibold text-text-primary'
                      : 'font-medium text-text-secondary group-hover:text-text-primary'
                  }`}
                >
                  {intl.formatMessage(i18n[option.labelKey])}
                </span>
                {active && (
                  <span
                    aria-hidden="true"
                    className="inline-flex h-3.5 w-3.5 shrink-0 items-center justify-center rounded-full bg-accent text-accent-contrast"
                  >
                    <Check className="h-2 w-2" strokeWidth={2.6} />
                  </span>
                )}
              </div>
            </button>
          );
        })}
      </div>
    </div>
  );
};

export default ThemeSelector;
