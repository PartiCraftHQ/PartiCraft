import { useEffect, useState, type CSSProperties } from 'react';
import { Typography } from './Typography';
import { Check, RotateCcw } from 'lucide-react';
import { defineMessages, useIntl } from '../../../i18n';
import { Card, CardContent, CardHeader, CardTitle } from '../../ui/card';
import { Switch } from '../../ui/switch';
import ThemeSelector from '../../Sidebar/ThemeSelector';
import {
  ACCENT_COLOR_TOKENS,
  UI_ZOOM_PERCENTS,
  type AccentColorPreset,
  type ChatWidthMode,
  type SurfaceRadiusStyle,
  type UiDensity,
} from '../../../utils/settings';
import {
  getUiAppearancePreferences,
  hydrateUiAppearancePreferences,
  subscribeUiAppearancePreferences,
  updateUiAppearancePreference,
} from '../../../utils/uiPreferences';

const i18n = defineMessages({
  themeCardTitle: { id: 'settings.theme.title', defaultMessage: 'Theme' },
  accentTitle: { id: 'settings.appearance.accent.title', defaultMessage: 'Accent color' },

  surfaceCardTitle: {
    id: 'settings.appearance.surfaceRadius.title',
    defaultMessage: 'Window & corner style',
  },
  surfaceSoft: {
    id: 'settings.appearance.surfaceRadius.soft',
    defaultMessage: 'Soft floating (18px)',
  },
  surfaceStandard: {
    id: 'settings.appearance.surfaceRadius.standard',
    defaultMessage: 'Standard (12px)',
  },
  surfaceCompact: {
    id: 'settings.appearance.surfaceRadius.compact',
    defaultMessage: 'Crisp compact (6px)',
  },

  layoutCardTitle: {
    id: 'settings.appearance.layout.title',
    defaultMessage: 'Layout',
  },
  uiZoomTitle: { id: 'settings.display.uiZoom.title', defaultMessage: 'Interface zoom' },
  uiDensityTitle: { id: 'settings.display.uiDensity.title', defaultMessage: 'Interface density' },
  densityCompact: { id: 'settings.display.uiDensity.compact', defaultMessage: 'Compact' },
  densityDefault: { id: 'settings.display.uiDensity.default', defaultMessage: 'Default' },
  densityComfortable: {
    id: 'settings.display.uiDensity.comfortable',
    defaultMessage: 'Comfortable',
  },
  chatWidthTitle: {
    id: 'settings.display.chatWidth.title',
    defaultMessage: 'Conversation reading width',
  },
  chatWidthCentered: { id: 'settings.display.chatWidth.centered', defaultMessage: 'Centered' },
  chatWidthFluid: { id: 'settings.display.chatWidth.fluid', defaultMessage: 'Fluid' },
  contrast: { id: 'settings.appearance.contrast', defaultMessage: 'Contrast' },
  resetContrast: { id: 'settings.appearance.resetContrast', defaultMessage: 'Reset contrast' },
  codeLigaturesTitle: {
    id: 'settings.display.codeLigatures.title',
    defaultMessage: 'Programming ligatures',
  },
  codeLineNumbersTitle: {
    id: 'chatSettings.codeLineNumbers.title',
    defaultMessage: 'Show code line numbers',
  },
  codeWordWrapTitle: {
    id: 'chatSettings.codeWordWrap.title',
    defaultMessage: 'Wrap code block lines',
  },

  transparentSidebar: {
    id: 'settings.display.transparentSidebar.title',
    defaultMessage: 'Transparent sidebar',
  },
  reduceMotionTitle: { id: 'settings.display.reduceMotion.title', defaultMessage: 'Reduce motion' },
});

const ACCENT_OPTIONS: ReadonlyArray<{
  id: AccentColorPreset;
  ariaLabel: string;
  swatch: string | null;
}> = [
  { id: 'default', ariaLabel: 'Default', swatch: null },
  { id: 'glacier', ariaLabel: 'Accent 1', swatch: ACCENT_COLOR_TOKENS.glacier.swatch },
  { id: 'aurora', ariaLabel: 'Accent 2', swatch: ACCENT_COLOR_TOKENS.aurora.swatch },
  { id: 'sage', ariaLabel: 'Accent 3', swatch: ACCENT_COLOR_TOKENS.sage.swatch },
  { id: 'amber', ariaLabel: 'Accent 4', swatch: ACCENT_COLOR_TOKENS.amber.swatch },
  { id: 'terracotta', ariaLabel: 'Accent 5', swatch: ACCENT_COLOR_TOKENS.terracotta.swatch },
  { id: 'graphite', ariaLabel: 'Accent 6', swatch: ACCENT_COLOR_TOKENS.graphite.swatch },
];

const SURFACE_RADIUS_OPTIONS: ReadonlyArray<{
  id: SurfaceRadiusStyle;
  labelKey: keyof typeof i18n;
  radiusPx: number;
}> = [
  { id: 'soft', labelKey: 'surfaceSoft', radiusPx: 18 },
  { id: 'standard', labelKey: 'surfaceStandard', radiusPx: 12 },
  { id: 'compact', labelKey: 'surfaceCompact', radiusPx: 6 },
];

export default function AppearanceSettingsSection() {
  const intl = useIntl();
  const [uiPrefs, setUiPrefs] = useState(getUiAppearancePreferences);

  useEffect(() => {
    const unsubscribe = subscribeUiAppearancePreferences(setUiPrefs);
    void hydrateUiAppearancePreferences();
    return unsubscribe;
  }, []);

  return (
    <div className="space-y-4 pb-4" data-testid="appearance-settings-section">
      {/* 1. Theme & Accent Color */}
      <Card>
        <CardHeader className="pb-0">
          <CardTitle className="font-medium">{intl.formatMessage(i18n.themeCardTitle)}</CardTitle>
        </CardHeader>
        <CardContent className="space-y-5 px-4 pt-3">
          <ThemeSelector hideTitle horizontal />
          <div className="flex flex-wrap items-center justify-between gap-3">
            <label htmlFor="appearance-contrast" className="text-sm font-medium text-text-primary">
              {intl.formatMessage(i18n.contrast)}
            </label>
            <div className="flex items-center gap-3">
              {uiPrefs.appearanceContrast !== 100 && (
                <button
                  type="button"
                  aria-label={intl.formatMessage(i18n.resetContrast)}
                  onClick={() => void updateUiAppearancePreference('appearanceContrast', 100)}
                >
                  <RotateCcw className="size-3.5" />
                </button>
              )}
              <output
                htmlFor="appearance-contrast"
                className="min-w-14 rounded-md bg-background-secondary px-2 py-1 text-center text-sm tabular-nums"
              >
                {uiPrefs.appearanceContrast}%
              </output>
              <input
                id="appearance-contrast"
                type="range"
                min={50}
                max={200}
                step={5}
                className="w-36 cursor-pointer accent-[var(--pc-accent)]"
                value={uiPrefs.appearanceContrast}
                onChange={(event) =>
                  void updateUiAppearancePreference(
                    'appearanceContrast',
                    event.target.valueAsNumber
                  )
                }
              />
            </div>
          </div>

          <div className="border-t border-border-primary/75 pt-4">
            <div className="mb-2.5">
              <h3 className="text-sm font-medium text-text-primary">
                {intl.formatMessage(i18n.accentTitle)}
              </h3>
            </div>
            <div
              role="radiogroup"
              aria-label={intl.formatMessage(i18n.accentTitle)}
              className="flex flex-wrap items-center gap-3"
            >
              {ACCENT_OPTIONS.map((option) => {
                const active = uiPrefs.accentColorPreset === option.id;
                const swatchStyle: CSSProperties = option.swatch
                  ? {
                      backgroundColor: option.swatch,
                      ...(active
                        ? ({ '--tw-ring-color': option.swatch } as CSSProperties)
                        : undefined),
                    }
                  : {
                      background: 'linear-gradient(135deg, #245bb5 50%, #24574a 50%)',
                    };
                return (
                  <button
                    key={option.id}
                    type="button"
                    role="radio"
                    aria-checked={active}
                    aria-label={option.ariaLabel}
                    data-testid={`accent-color-${option.id}`}
                    onClick={() =>
                      void updateUiAppearancePreference('accentColorPreset', option.id)
                    }
                    style={swatchStyle}
                    className={`relative inline-flex h-8 w-8 shrink-0 items-center justify-center rounded-full border border-black/15 transition-transform outline-none hover:scale-105 focus-visible:ring-2 focus-visible:ring-accent focus-visible:ring-offset-2 focus-visible:ring-offset-surface-raised dark:border-white/20 ${
                      active ? 'ring-2 ring-accent ring-offset-2 ring-offset-surface-raised' : ''
                    }`}
                  >
                    {active && (
                      <Check
                        aria-hidden="true"
                        className="h-3.5 w-3.5 text-white"
                        strokeWidth={2.5}
                      />
                    )}
                  </button>
                );
              })}
            </div>
          </div>
        </CardContent>
      </Card>

      {/* 2. Window & Corner Style */}
      <Card>
        <CardHeader className="pb-0">
          <CardTitle className="font-medium">{intl.formatMessage(i18n.surfaceCardTitle)}</CardTitle>
        </CardHeader>
        <CardContent className="px-4 pt-3">
          <div
            role="radiogroup"
            aria-label={intl.formatMessage(i18n.surfaceCardTitle)}
            className="grid grid-cols-1 gap-2.5 sm:grid-cols-3"
          >
            {SURFACE_RADIUS_OPTIONS.map((option) => {
              const active = uiPrefs.surfaceRadiusStyle === option.id;
              return (
                <button
                  key={option.id}
                  type="button"
                  role="radio"
                  aria-checked={active}
                  data-testid={`surface-radius-${option.id}`}
                  onClick={() => void updateUiAppearancePreference('surfaceRadiusStyle', option.id)}
                  className={`flex items-center gap-3 rounded-2xl border p-2.5 text-left transition-all outline-none focus-visible:ring-2 focus-visible:ring-accent ${
                    active
                      ? 'border-accent bg-accent-soft/60 ring-2 ring-accent/25'
                      : 'border-border-primary/80 bg-background-secondary/45 hover:border-border-tertiary'
                  }`}
                >
                  <span
                    aria-hidden="true"
                    className="flex h-10 w-12 shrink-0 items-end justify-end overflow-hidden rounded-lg bg-background-tertiary/90 p-1.5"
                  >
                    <span
                      className="h-7 w-9 border-l-2 border-t-2 border-accent bg-background-primary"
                      style={{
                        borderTopLeftRadius: `${Math.max(3, Math.round(option.radiusPx * 0.72))}px`,
                      }}
                    />
                  </span>
                  <span
                    className={`text-xs ${
                      active ? 'font-semibold text-text-primary' : 'font-medium text-text-secondary'
                    }`}
                  >
                    {intl.formatMessage(i18n[option.labelKey])}
                  </span>
                </button>
              );
            })}
          </div>
        </CardContent>
      </Card>

      {/* 3. Layout */}
      <Card>
        <CardHeader className="pb-0">
          <CardTitle className="font-medium">{intl.formatMessage(i18n.layoutCardTitle)}</CardTitle>
        </CardHeader>
        <CardContent className="divide-y divide-border-primary px-4 pt-2">
          {/* UI Zoom */}
          <div className="flex flex-wrap items-center justify-between gap-4 py-3 first:pt-1 last:pb-1">
            <div>
              <h3 className="text-sm font-medium text-text-primary">
                {intl.formatMessage(i18n.uiZoomTitle)}
              </h3>
            </div>
            <div
              role="radiogroup"
              aria-label={intl.formatMessage(i18n.uiZoomTitle)}
              className="inline-flex shrink-0 gap-0.5 rounded-xl border border-border-primary bg-background-secondary p-0.5"
            >
              {UI_ZOOM_PERCENTS.map((percent) => {
                const active = uiPrefs.uiZoomPercent === percent;
                return (
                  <button
                    key={percent}
                    type="button"
                    role="radio"
                    aria-checked={active}
                    data-testid={`ui-zoom-${percent}`}
                    onClick={() => void updateUiAppearancePreference('uiZoomPercent', percent)}
                    className={`rounded-lg px-2.5 py-1 font-mono text-xs tabular-nums transition-colors ${
                      active
                        ? 'bg-surface-raised font-medium text-text-primary shadow-sm ring-1 ring-border-secondary'
                        : 'text-text-secondary hover:text-text-primary'
                    }`}
                  >
                    {`${percent}%`}
                  </button>
                );
              })}
            </div>
          </div>

          {/* Interface Density with spacing visual */}
          <div className="flex flex-wrap items-center justify-between gap-4 py-3 first:pt-1 last:pb-1">
            <div>
              <h3 className="text-sm font-medium text-text-primary">
                {intl.formatMessage(i18n.uiDensityTitle)}
              </h3>
            </div>
            <div
              role="radiogroup"
              aria-label={intl.formatMessage(i18n.uiDensityTitle)}
              className="inline-flex shrink-0 gap-0.5 rounded-xl border border-border-primary bg-background-secondary p-0.5"
            >
              {(
                [
                  ['compact', i18n.densityCompact, 'gap-[2px]'],
                  ['default', i18n.densityDefault, 'gap-[3.5px]'],
                  ['comfortable', i18n.densityComfortable, 'gap-[5px]'],
                ] as const
              ).map(([density, msg, gapClass]) => {
                const active = uiPrefs.uiDensity === density;
                return (
                  <button
                    key={density}
                    type="button"
                    role="radio"
                    aria-checked={active}
                    data-testid={`ui-density-${density}`}
                    onClick={() =>
                      void updateUiAppearancePreference('uiDensity', density as UiDensity)
                    }
                    className={`inline-flex items-center gap-1.5 rounded-lg px-2.5 py-1 text-xs transition-colors ${
                      active
                        ? 'bg-surface-raised font-medium text-text-primary shadow-sm ring-1 ring-border-secondary'
                        : 'text-text-secondary hover:text-text-primary'
                    }`}
                  >
                    <span aria-hidden="true" className={`flex flex-col ${gapClass}`}>
                      <span className="block h-[1.5px] w-3 rounded-full bg-current opacity-80" />
                      <span className="block h-[1.5px] w-2.5 rounded-full bg-current opacity-60" />
                      <span className="block h-[1.5px] w-3 rounded-full bg-current opacity-80" />
                    </span>
                    <span>{intl.formatMessage(msg)}</span>
                  </button>
                );
              })}
            </div>
          </div>

          {/* Reading Width with column layout visual */}
          <div className="flex flex-wrap items-center justify-between gap-4 py-3 first:pt-1 last:pb-1">
            <div>
              <h3 className="text-sm font-medium text-text-primary">
                {intl.formatMessage(i18n.chatWidthTitle)}
              </h3>
            </div>
            <div
              role="radiogroup"
              aria-label={intl.formatMessage(i18n.chatWidthTitle)}
              className="inline-flex shrink-0 gap-0.5 rounded-xl border border-border-primary bg-background-secondary p-0.5"
            >
              {(
                [
                  ['centered', i18n.chatWidthCentered, 'w-2.5'],
                  ['fluid', i18n.chatWidthFluid, 'w-4'],
                ] as const
              ).map(([mode, msg, barWidth]) => {
                const active = uiPrefs.chatWidthMode === mode;
                return (
                  <button
                    key={mode}
                    type="button"
                    role="radio"
                    aria-checked={active}
                    data-testid={`chat-width-${mode}`}
                    onClick={() =>
                      void updateUiAppearancePreference('chatWidthMode', mode as ChatWidthMode)
                    }
                    className={`inline-flex items-center gap-1.5 rounded-lg px-2.5 py-1 text-xs transition-colors ${
                      active
                        ? 'bg-surface-raised font-medium text-text-primary shadow-sm ring-1 ring-border-secondary'
                        : 'text-text-secondary hover:text-text-primary'
                    }`}
                  >
                    <span
                      aria-hidden="true"
                      className="flex h-3.5 w-5 items-center justify-center rounded-[3px] border border-current/35"
                    >
                      <span className={`h-1.5 rounded-[1px] bg-current/70 ${barWidth}`} />
                    </span>
                    <span>{intl.formatMessage(msg)}</span>
                  </button>
                );
              })}
            </div>
          </div>

          <div className="flex items-center justify-between gap-4 py-3">
            <div>
              <h3 className="text-sm font-medium text-text-primary">
                {intl.formatMessage(i18n.transparentSidebar)}
              </h3>
            </div>
            <Switch
              aria-label={intl.formatMessage(i18n.transparentSidebar)}
              checked={uiPrefs.transparentSidebar}
              onCheckedChange={(checked) =>
                void updateUiAppearancePreference('transparentSidebar', checked)
              }
              variant="mono"
            />
          </div>

          {/* Reduce Motion */}
          <div className="flex items-center justify-between gap-4 py-3 last:pb-1">
            <div>
              <h3 className="text-sm font-medium text-text-primary">
                {intl.formatMessage(i18n.reduceMotionTitle)}
              </h3>
            </div>
            <Switch
              aria-label={intl.formatMessage(i18n.reduceMotionTitle)}
              data-testid="reduce-motion-switch"
              checked={uiPrefs.reduceMotion}
              onCheckedChange={(checked) =>
                void updateUiAppearancePreference('reduceMotion', checked)
              }
              variant="mono"
            />
          </div>
        </CardContent>
      </Card>

      <Typography preferences={uiPrefs} />
      <Card>
        <CardContent className="divide-y divide-border-primary px-4">
          {/* Code Ligatures */}
          <div className="flex items-center justify-between gap-4 py-3">
            <div>
              <h3 className="text-sm font-medium text-text-primary">
                {intl.formatMessage(i18n.codeLigaturesTitle)}
              </h3>
            </div>
            <Switch
              aria-label={intl.formatMessage(i18n.codeLigaturesTitle)}
              data-testid="code-ligatures-switch"
              checked={uiPrefs.codeLigatures}
              onCheckedChange={(checked) =>
                void updateUiAppearancePreference('codeLigatures', checked)
              }
              variant="mono"
            />
          </div>

          {/* Show Code Line Numbers */}
          <div className="flex items-center justify-between gap-4 py-3">
            <div>
              <h3 className="text-sm font-medium text-text-primary">
                {intl.formatMessage(i18n.codeLineNumbersTitle)}
              </h3>
            </div>
            <Switch
              aria-label={intl.formatMessage(i18n.codeLineNumbersTitle)}
              data-testid="code-line-numbers-switch"
              checked={uiPrefs.codeShowLineNumbers}
              onCheckedChange={(checked) =>
                void updateUiAppearancePreference('codeShowLineNumbers', checked)
              }
              variant="mono"
            />
          </div>

          {/* Wrap Code Block Lines */}
          <div className="flex items-center justify-between gap-4 py-3">
            <div>
              <h3 className="text-sm font-medium text-text-primary">
                {intl.formatMessage(i18n.codeWordWrapTitle)}
              </h3>
            </div>
            <Switch
              aria-label={intl.formatMessage(i18n.codeWordWrapTitle)}
              data-testid="code-word-wrap-switch"
              checked={uiPrefs.codeWordWrap}
              onCheckedChange={(checked) =>
                void updateUiAppearancePreference('codeWordWrap', checked)
              }
              variant="mono"
            />
          </div>
        </CardContent>
      </Card>
    </div>
  );
}
