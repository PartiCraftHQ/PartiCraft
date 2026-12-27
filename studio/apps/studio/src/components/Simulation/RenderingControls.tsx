import { useId, useState } from 'react';
import {
  Box,
  ChevronDown,
  Circle,
  CircleDot,
  Diamond,
  Disc,
  Square,
} from 'lucide-react';
import { defineMessages, useIntl } from '../../i18n';
import { AppSelect } from '../ui/AppSelect';
import { HintTooltip } from '../ui/Tooltip';
import type { ParticleShape, ViewSettings } from './viewSettings';

export const renderingMessages = defineMessages({
  title: { id: 'mpm.render.title', defaultMessage: 'Rendering' },
  advanced: { id: 'mpm.render.advanced', defaultMessage: 'Advanced rendering' },
  appearance: { id: 'mpm.render.appearance', defaultMessage: 'Particle appearance' },
  field: { id: 'mpm.render.field', defaultMessage: 'Field colors' },
  water: { id: 'mpm.render.water', defaultMessage: 'Water surface' },
  waterHint: {
    id: 'mpm.render.waterHint',
    defaultMessage: 'Water appearance · switch to field colors to inspect values',
  },
  waterScope: {
    id: 'mpm.render.waterScope',
    defaultMessage:
      'Applies to the displayed particles. For mixed materials, select the water material first.',
  },
  unsupported: {
    id: 'mpm.render.unsupported',
    defaultMessage: 'Water rendering is unavailable on this graphics device.',
  },
  lighting: { id: 'mpm.render.lighting', defaultMessage: 'Lighting' },
  shadows: { id: 'mpm.render.shadows', defaultMessage: 'Ground shadows' },
  outline: { id: 'mpm.render.outline', defaultMessage: 'Particle outline' },
  shape: { id: 'mpm.render.shape', defaultMessage: 'Particle shape' },
  sphere: { id: 'mpm.render.sphere', defaultMessage: 'Sphere' },
  disc: { id: 'mpm.render.disc', defaultMessage: 'Disc' },
  cube: { id: 'mpm.render.cube', defaultMessage: 'Cube' },
  square: { id: 'mpm.render.square', defaultMessage: 'Square' },
  diamond: { id: 'mpm.render.diamond', defaultMessage: 'Diamond' },
  ring: { id: 'mpm.render.ring', defaultMessage: 'Ring' },
  size: { id: 'mpm.render.size', defaultMessage: 'Particle size' },
  resetSize: { id: 'mpm.render.resetSize', defaultMessage: 'Reset particle size' },
  fixedSize: {
    id: 'mpm.render.fixedSize',
    defaultMessage: 'Relative to the initial size; fixed across all frames.',
  },
});

const SHAPE_OPTIONS: ReadonlyArray<{
  id: ParticleShape;
  Icon: typeof Circle;
}> = [
  { id: 'sphere', Icon: Circle },
  { id: 'disc', Icon: Disc },
  { id: 'cube', Icon: Box },
  { id: 'square', Icon: Square },
  { id: 'diamond', Icon: Diamond },
  { id: 'ring', Icon: CircleDot },
];

export function RenderingControls({
  settings,
  onChange,
  hasParticles,
  waterAvailable,
  onSelectOpenChange,
}: {
  settings: ViewSettings;
  onChange: (settings: ViewSettings) => void;
  hasParticles: boolean;
  waterAvailable: boolean;
  onSelectOpenChange?: (open: boolean) => void;
}) {
  const intl = useIntl(),
    id = useId();
  const [advancedOpen, setAdvancedOpen] = useState(false);
  const t = (key: keyof typeof renderingMessages) => intl.formatMessage(renderingMessages[key]);
  return (
    <div className="space-y-2">
      {hasParticles && (
        <div className="px-1.5 pt-0.5">
          <div className="viewport-text flex items-center justify-between text-xs">
            <HintTooltip content={t('fixedSize')} side="top">
              <label htmlFor={`${id}-size`}>{t('size')}</label>
            </HintTooltip>
            <HintTooltip content={t('resetSize')} side="top">
              <button
                type="button"
                aria-label={t('resetSize')}
                className="viewport-soft rounded-md px-2 py-0.5 font-mono text-xs leading-[1.45] tabular-nums transition-colors"
                onClick={() => onChange({ ...settings, particleScale: 1 })}
              >
                {settings.particleScale.toFixed(2)}×
              </button>
            </HintTooltip>
          </div>
          <input
            id={`${id}-size`}
            type="range"
            min="0.25"
            max="4"
            step="0.05"
            value={settings.particleScale}
            className="square-range my-1.5 block h-4 w-full"
            onChange={(e) => onChange({ ...settings, particleScale: Number(e.target.value) })}
          />
        </div>
      )}

      {hasParticles && waterAvailable && (
        <>
          <div className="px-1.5 space-y-1">
            <label className="viewport-text block text-xs" htmlFor={`${id}-appearance`}>
              {t('appearance')}
            </label>
            <AppSelect
              id={`${id}-appearance`}
              size="sm"
              tone="viewport"
              value={settings.appearance}
              onOpenChange={onSelectOpenChange}
              onValueChange={(val) =>
                onChange({ ...settings, appearance: val as ViewSettings['appearance'] })
              }
              options={[
                { value: 'field', label: t('field') },
                { value: 'water', label: t('water') },
              ]}
            />
          </div>
          {settings.appearance === 'water' && (
            <p className="viewport-muted px-1.5 text-xs leading-[1.45]">{t('waterScope')}</p>
          )}
        </>
      )}

      <button
        type="button"
        aria-expanded={advancedOpen}
        onClick={() => setAdvancedOpen((current) => !current)}
        className="viewport-muted viewport-button flex min-h-7 w-full items-center justify-between rounded-lg px-1.5 text-xs leading-[1.45] font-medium transition-colors"
      >
        <span>{t('advanced')}</span>
        <ChevronDown
          className={`h-3.5 w-3.5 transition-transform duration-150 ${advancedOpen ? 'rotate-180' : ''}`}
          aria-hidden="true"
        />
      </button>

      {advancedOpen && (
        <div className="space-y-2 pt-0.5">
          {hasParticles && (
            <div className="space-y-1.5 px-1.5">
              <div className="space-y-1">
                <label className="viewport-text block text-xs" htmlFor={`${id}-shape`}>
                  {t('shape')}
                </label>
                <AppSelect
                  id={`${id}-shape`}
                  size="sm"
                  tone="viewport"
                  value={settings.particleShape}
                  disabled={settings.appearance === 'water'}
                  onOpenChange={onSelectOpenChange}
                  onValueChange={(val) =>
                    onChange({
                      ...settings,
                      particleShape: val as ViewSettings['particleShape'],
                    })
                  }
                  options={SHAPE_OPTIONS.map(({ id: shape }) => ({
                    value: shape,
                    label: t(shape),
                  }))}
                />
              </div>
              <div
                className="viewport-soft viewport-border grid grid-cols-6 gap-0.5 rounded-lg border p-0.5"
                role="group"
                aria-label={t('shape')}
              >
                {SHAPE_OPTIONS.map(({ id: shape, Icon }) => {
                  const active = settings.particleShape === shape;
                  const label = t(shape);
                  return (
                    <HintTooltip key={shape} content={label} side="top">
                      <button
                        type="button"
                        disabled={settings.appearance === 'water'}
                        aria-label={label}
                        aria-pressed={active}
                        onClick={() => onChange({ ...settings, particleShape: shape })}
                        className={`no-drag flex h-6 items-center justify-center rounded-md transition-colors disabled:opacity-40 ${
                          active
                            ? 'bg-[var(--viewport-accent,#2563eb)] text-[var(--viewport-accent-fg,#ffffff)] shadow-sm'
                            : 'viewport-button opacity-80'
                        }`}
                      >
                        <Icon className="h-3.5 w-3.5" aria-hidden="true" />
                      </button>
                    </HintTooltip>
                  );
                })}
              </div>
            </div>
          )}
          {(['outline', 'lighting', 'shadows'] as const).map((key) => {
            const settingKey = key === 'outline' ? 'particleOutline' : key;
            if (key === 'outline' && !hasParticles) return null;
            const disabled =
              (key === 'shadows' && !settings.lighting) ||
              (key === 'outline' && settings.appearance === 'water');
            return (
              <button
                key={key}
                type="button"
                role="switch"
                aria-checked={settings[settingKey]}
                disabled={disabled}
                className="viewport-text viewport-button flex min-h-8 w-full items-center justify-between rounded-lg px-1.5 text-xs transition-colors disabled:opacity-40"
                onClick={() => onChange({ ...settings, [settingKey]: !settings[settingKey] })}
              >
                <span>{t(key)}</span>
                <span
                  className={`flex h-4 w-7 items-center rounded-full p-0.5 transition-colors ${
                    settings[settingKey]
                      ? 'bg-[var(--viewport-accent,#2563eb)]'
                      : 'bg-[var(--viewport-bar-stroke,rgba(128,128,128,0.35))]'
                  }`}
                >
                  <span
                    className={`h-3 w-3 rounded-full shadow-sm transition-transform ${
                      settings[settingKey]
                        ? 'translate-x-3 bg-[var(--viewport-accent-fg,#ffffff)]'
                        : 'translate-x-0 bg-white'
                    }`}
                  />
                </span>
              </button>
            );
          })}
        </div>
      )}
    </div>
  );
}
