import { useState } from 'react';
import * as Popover from '@radix-ui/react-popover';
import { Check, ChevronDown, FileCode2, Terminal } from 'lucide-react';
import { defineMessages, useIntl } from '../../../i18n';
import { AppSelect } from '../../ui/AppSelect';
import { Card, CardContent, CardHeader, CardTitle } from '../../ui/card';
import {
  CHAT_FONT_SIZES_PX,
  isValidFontFamily,
  resolveCodeFontStack,
  resolveUiFontStack,
  type ChatFontSizePx,
  type CodeFontFamily,
} from '../../../utils/settings';
import {
  updateUiAppearancePreference,
  type UiAppearancePreferences,
} from '../../../utils/uiPreferences';

const labels = defineMessages({
  title: { id: 'settings.typography.title', defaultMessage: 'Typography' },
  ui: { id: 'settings.typography.ui', defaultMessage: 'Interface font' },
  mono: { id: 'settings.display.codeFont.title', defaultMessage: 'Monospace font' },
  system: { id: 'settings.typography.system', defaultMessage: 'System default' },
  size: { id: 'settings.typography.size', defaultMessage: 'Font size' },
  search: { id: 'settings.typography.search', defaultMessage: 'Search fonts' },
  preview: { id: 'settings.typography.preview', defaultMessage: 'Mesh preview' },
});

const uiFonts = [
  'Inter Variable',
  'HarmonyOS Sans SC',
  'PingFang SC',
  'Microsoft YaHei UI',
  'Segoe UI',
  'SF Pro Text',
  'Noto Sans SC',
  'Source Han Sans SC',
  'IBM Plex Sans',
  'Geist',
];
const monoFonts = [
  'Consolas',
  'JetBrains Mono',
  'Cascadia Code',
  'Fira Code',
  'SF Mono',
  'IBM Plex Mono',
  'Source Code Pro',
  'Menlo',
];
const legacyFonts: Record<string, string> = {
  cascadia: 'Cascadia Code',
  jetbrains: 'JetBrains Mono',
  consolas: 'Consolas',
};
const monoSizes = [11, 12, 13, 14, 15, 16, 17, 18];
let installed: string[] | undefined;
let fixedWidth: string[] | undefined;

async function listFonts(mono: boolean) {
  const source = window as Window & { queryLocalFonts?: () => Promise<{ family: string }[]> };
  if (!source.queryLocalFonts) return [];
  if (!installed) {
    const records = await source.queryLocalFonts();
    installed = [...new Set(records.map((record) => record.family))]
      .filter((family) => isValidFontFamily(family) && !family.startsWith('.'))
      .sort((a, b) => a.localeCompare(b));
  }
  if (!mono) return installed;
  if (!fixedWidth) {
    const context = document.createElement('canvas').getContext('2d');
    fixedWidth = installed.filter((family) => {
      if (!context) return /mono|code|fixed|console/i.test(family);
      context.font = `16px "${family}", sans-serif`;
      return context.measureText('iiii').width === context.measureText('WWWW').width;
    });
  }
  return fixedWidth;
}

function FontRow({
  label,
  font,
  size,
  mono = false,
}: {
  label: string;
  font: string;
  size: number;
  mono?: boolean;
}) {
  const intl = useIntl();
  const [open, setOpen] = useState(false);
  const [query, setQuery] = useState('');
  const [local, setLocal] = useState<string[]>([]);
  const selected = mono ? (legacyFonts[font] ?? font.replace(/^local:/, '')) : font;
  const system = intl.formatMessage(labels.system);
  const choices = [...new Set(['system', ...(mono ? monoFonts : uiFonts), selected, ...local])];
  const choose = (family: string) => {
    if (mono) {
      const value =
        Object.keys(legacyFonts).find((key) => legacyFonts[key] === family) ??
        (family === 'system' ? family : `local:${family}`);
      void updateUiAppearancePreference('codeFontFamily', value as CodeFontFamily);
    } else {
      void updateUiAppearancePreference('uiFontFamily', family);
    }
    setOpen(false);
  };
  return (
    <div className="mb-2 flex flex-wrap items-center justify-between gap-2">
      <h3 className="text-sm font-medium text-text-primary">{label}</h3>
      <div className="flex min-w-0 flex-wrap items-center gap-2">
        <Popover.Root
          open={open}
          onOpenChange={(next) => {
            setOpen(next);
            setQuery('');
            if (next)
              void listFonts(mono)
                .then(setLocal)
                .catch(() => {});
          }}
        >
          <Popover.Trigger
            aria-label={label}
            className="flex h-9 w-48 max-w-full items-center justify-between gap-2 rounded-lg border border-border-secondary px-3 text-sm text-text-primary shadow-xs"
          >
            <span className="truncate">{selected === 'system' ? system : selected}</span>
            <ChevronDown className="size-3.5 shrink-0 text-text-secondary" />
          </Popover.Trigger>
          <Popover.Portal>
            <Popover.Content
              align="end"
              sideOffset={5}
              className="z-[200] w-64 overflow-hidden rounded-xl border border-border-primary bg-surface-raised p-1.5 text-sm text-text-primary shadow-md"
            >
              <input
                type="search"
                value={query}
                onChange={(event) => setQuery(event.target.value)}
                aria-label={intl.formatMessage(labels.search)}
                placeholder={intl.formatMessage(labels.search)}
                className="mb-1 w-full border-b border-border-primary px-2 py-1.5 outline-none"
              />
              <div className="max-h-56 overflow-y-auto">
                {choices.map((family) => {
                  const name = family === 'system' ? system : family;
                  if (!name.toLowerCase().includes(query.trim().toLowerCase())) return null;
                  return (
                    <button
                      key={family}
                      type="button"
                      aria-pressed={family === selected}
                      className="flex w-full items-center justify-between rounded-md px-2 py-1.5 text-left hover:bg-background-secondary"
                      onClick={() => choose(family)}
                    >
                      <span className="truncate">{name}</span>
                      {family === selected && <Check className="size-3.5" />}
                    </button>
                  );
                })}
              </div>
            </Popover.Content>
          </Popover.Portal>
        </Popover.Root>
        <AppSelect
          className="w-28 tabular-nums"
          aria-label={`${label} · ${intl.formatMessage(labels.size)}`}
          value={String(size)}
          options={(mono ? monoSizes : CHAT_FONT_SIZES_PX).map((px) => ({
            value: String(px),
            label: `${px} px`,
          }))}
          onValueChange={(value) =>
            mono
              ? void updateUiAppearancePreference('codeFontSizePx', Number(value))
              : void updateUiAppearancePreference('chatFontSizePx', Number(value) as ChatFontSizePx)
          }
        />
      </div>
    </div>
  );
}

export function Typography({ preferences: prefs }: { preferences: UiAppearancePreferences }) {
  const intl = useIntl();
  return (
    <Card>
      <CardHeader className="pb-0">
        <CardTitle>{intl.formatMessage(labels.title)}</CardTitle>
      </CardHeader>
      <CardContent className="divide-y divide-border-primary px-4">
        <div className="py-3">
          <FontRow
            label={intl.formatMessage(labels.ui)}
            font={prefs.uiFontFamily}
            size={prefs.chatFontSizePx}
          />
          <div
            data-testid="chat-font-live-preview"
            className="rounded-lg border border-border-secondary px-3 py-2 text-text-primary"
            style={{
              fontFamily: resolveUiFontStack(prefs.uiFontFamily),
              fontSize: prefs.chatFontSizePx,
            }}
          >
            {intl.formatMessage(labels.preview)} ·{' '}
            <span className="text-accent-strong">PartiCraft</span> / model.step · 128 × 64 × 32
          </div>
        </div>
        <div className="py-3">
          <FontRow
            label={intl.formatMessage(labels.mono)}
            font={prefs.codeFontFamily}
            size={prefs.codeFontSizePx}
            mono
          />
          <div
            data-testid="code-style-live-preview"
            data-line-numbers={prefs.codeShowLineNumbers}
            data-word-wrap={prefs.codeWordWrap}
            data-ligatures={prefs.codeLigatures}
            className="space-y-2 leading-relaxed text-text-primary"
            style={{
              fontFamily: resolveCodeFontStack(prefs.codeFontFamily),
              fontSize: prefs.codeFontSizePx,
              fontVariantLigatures: prefs.codeLigatures ? 'normal' : 'none',
            }}
          >
            <div className="overflow-x-auto rounded-lg bg-background-secondary py-2">
              <div className="mb-1 flex items-center gap-2 px-3">
                <FileCode2 className="size-3.5 text-accent-strong" />
                mesh.ts
                <span className="ml-auto text-text-danger">−1</span>
                <span className="text-text-success">+1</span>
              </div>
              {[
                'const cells = grid.shape',
                'return cells[0]',
                'return cells.reduce((a, b) => a * b) // 0O 1lI',
              ].map((line, i) => (
                <div
                  key={line}
                  className={`flex min-w-fit gap-3 border-l-2 px-3 ${
                    i === 1
                      ? 'border-text-danger bg-background-danger/10'
                      : i === 2
                        ? 'border-text-success bg-background-success/10'
                        : 'border-transparent'
                  }`}
                >
                  {prefs.codeShowLineNumbers && (
                    <span data-testid="code-preview-line-number" className="text-text-secondary">
                      {i === 0 ? 1 : 2}
                    </span>
                  )}
                  <span>{[' ', '−', '+'][i]}</span>
                  <span className={prefs.codeWordWrap ? 'whitespace-pre-wrap' : 'whitespace-pre'}>
                    {line}
                  </span>
                </div>
              ))}
            </div>
            <div className="rounded-lg border border-border-secondary px-3 py-2">
              <div className="flex items-center gap-2">
                <Terminal className="size-3.5 text-accent-strong" />
                python mesh.py
              </div>
              <div className="text-text-success">262144 cells · 0.18 s</div>
              <span className="text-accent-strong">›</span> _
            </div>
          </div>
        </div>
      </CardContent>
    </Card>
  );
}
