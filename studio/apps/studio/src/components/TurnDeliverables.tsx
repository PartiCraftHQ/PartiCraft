import { useCallback, useContext, useMemo, useState } from 'react';
import { ArrowUpRight, ChevronDown, FolderOpen } from 'lucide-react';
import { defineMessages, useIntl } from '../i18n';
import type { ContentBlock, ToolResponseMessageContent } from '../types/message';
import type { CadViewTarget } from '../geometry/precisionCad';
import type { GalleryImage } from './imagePresentation';
import { isGeometryCapturePath, projectFileName, projectFilePath } from '../projects/projectFileLinks';
import { ProjectFileSessionContext } from '../projects/ProjectFileContext';
import { acpGetSessionListItem } from '../acp/sessions';
import { AppEvents } from '../constants/events';
import ImagePreview from './ImagePreview';
import { Dialog, DialogContent, DialogTitle } from './ui/dialog';
import { HintTooltip } from './ui/Tooltip';
import { Z_INDEX } from './Layout/constants';
import {
  DeliverableFileIcon,
  DeliverableStackIcon,
  type DeliverableKind,
} from './DeliverableFileIcon';

export type { DeliverableKind };

const COLLAPSED_ROW_LIMIT = 3;

const i18n = defineMessages({
  title: {
    id: 'turnDeliverables.title',
    defaultMessage: 'Deliverables',
  },
  generatedFiles: {
    id: 'turnDeliverables.generatedFiles',
    defaultMessage: 'Generated {count} {count, plural, one {file} other {files}}',
  },
  openFolder: {
    id: 'turnDeliverables.openFolder',
    defaultMessage: 'Open folder',
  },
  viewModel: {
    id: 'turnDeliverables.viewModel',
    defaultMessage: 'View model',
  },
  revealInFolder: {
    id: 'turnDeliverables.revealInFolder',
    defaultMessage: 'Show in folder',
  },
  previewImage: {
    id: 'turnDeliverables.previewImage',
    defaultMessage: 'Preview image',
  },
  showMoreFiles: {
    id: 'turnDeliverables.showMoreFiles',
    defaultMessage: 'Show {count} more {count, plural, one {file} other {files}}',
  },
  collapseFiles: {
    id: 'turnDeliverables.collapseFiles',
    defaultMessage: 'Show fewer files',
  },
  failedToOpen: {
    id: 'turnDeliverables.failedToOpen',
    defaultMessage: 'Unable to locate deliverable file',
  },
  fileUnavailable: {
    id: 'turnDeliverables.fileUnavailable',
    defaultMessage: 'This file is missing or does not belong to this conversation.',
  },
});

export interface DeliverableItem {
  path: string;
  name: string;
  kind: DeliverableKind;
  format: string;
  sizeBytes?: number;
  previewSrc?: string;
  cad?: CadViewTarget;
}

const VALID_KINDS = new Set<DeliverableKind>([
  'geometry',
  'spreadsheet',
  'pdf',
  'document',
  'image',
  'gif',
  'video',
  'archive',
  'data',
]);

const GEOMETRY_EXTENSIONS = new Set([
  'step',
  'stp',
  'iges',
  'igs',
  'brep',
  'brp',
  'stl',
  'obj',
  'msh',
  'vtk',
  'vtu',
  'glb',
  'gltf',
]);

const SPREADSHEET_EXTENSIONS = new Set(['csv', 'tsv', 'xlsx', 'xls', 'ods', 'parquet']);
const PDF_EXTENSIONS = new Set(['pdf']);
const DOCUMENT_EXTENSIONS = new Set([
  'docx',
  'doc',
  'md',
  'markdown',
  'txt',
  'rtf',
  'tex',
  'html',
  'htm',
  'pptx',
  'ppt',
]);
const IMAGE_EXTENSIONS = new Set(['png', 'jpg', 'jpeg', 'webp', 'svg', 'bmp', 'tif', 'tiff']);
const GIF_EXTENSIONS = new Set(['gif']);
const VIDEO_EXTENSIONS = new Set(['mp4', 'webm', 'mov', 'avi', 'mkv', 'm4v']);
const ARCHIVE_EXTENSIONS = new Set(['zip', '7z', 'tar', 'gz', 'tgz', 'rar']);
const DATA_EXTENSIONS = new Set(['json', 'yaml', 'yml', 'xml', 'toml']);

function isRecord(value: unknown): value is Record<string, unknown> {
  return typeof value === 'object' && value !== null && !Array.isArray(value);
}

function fileExtension(filePath: string): string {
  const name = projectFileName(filePath);
  const dot = name.lastIndexOf('.');
  return dot >= 0 ? name.slice(dot + 1).toLowerCase() : '';
}

function splitDisplayPath(filePath: string, fallbackName: string): { dir: string; name: string } {
  const clean = filePath.replace(/\\/g, '/').replace(/^\.\//, '');
  const slash = clean.lastIndexOf('/');
  if (slash < 0) {
    return { dir: '', name: fallbackName || clean };
  }
  const rawDir = clean.slice(0, slash + 1);
  const displayDir = rawDir.replace(/(^|\/)models\/\.revisions\//i, '$1models/');
  return {
    dir: displayDir,
    name: fallbackName || clean.slice(slash + 1),
  };
}

function inferDeliverableKind(filePath: string, explicitKind?: unknown): DeliverableKind | null {
  const ext = fileExtension(filePath);
  if (GIF_EXTENSIONS.has(ext)) return 'gif';
  if (typeof explicitKind === 'string' && VALID_KINDS.has(explicitKind as DeliverableKind)) {
    return explicitKind as DeliverableKind;
  }
  if (GEOMETRY_EXTENSIONS.has(ext)) return 'geometry';
  if (SPREADSHEET_EXTENSIONS.has(ext)) return 'spreadsheet';
  if (PDF_EXTENSIONS.has(ext)) return 'pdf';
  if (DOCUMENT_EXTENSIONS.has(ext)) return 'document';
  if (IMAGE_EXTENSIONS.has(ext)) return 'image';
  if (VIDEO_EXTENSIONS.has(ext)) return 'video';
  if (ARCHIVE_EXTENSIONS.has(ext)) return 'archive';
  if (DATA_EXTENSIONS.has(ext)) return 'data';
  return null;
}

function inferFormatLabel(filePath: string, explicitFormat?: unknown): string {
  if (typeof explicitFormat === 'string' && explicitFormat.trim()) {
    return explicitFormat.trim().toUpperCase();
  }
  const ext = fileExtension(filePath);
  if (ext === 'stp') return 'STEP';
  if (ext === 'igs') return 'IGES';
  if (ext === 'brp') return 'BREP';
  if (ext === 'jpeg') return 'JPG';
  if (ext === 'markdown') return 'MD';
  if (ext === 'yml') return 'YAML';
  if (ext === 'htm') return 'HTML';
  return ext ? ext.toUpperCase() : 'FILE';
}

export function formatDeliverableSize(bytes?: number): string | null {
  if (typeof bytes !== 'number' || !Number.isFinite(bytes) || bytes <= 0) return null;
  if (bytes < 1024) return `${Math.round(bytes)} B`;
  if (bytes < 1024 * 1024) return `${(bytes / 1024).toFixed(1)} KB`;
  return `${(bytes / (1024 * 1024)).toFixed(2)} MB`;
}

function normalizeDeliverablePath(raw: string): string | null {
  const resolved = projectFilePath(raw);
  if (!resolved || isGeometryCapturePath(resolved)) return null;
  return resolved.replace(/\\/g, '/').replace(/^\.\//, '');
}

function tryParseJsonRecord(text: string): Record<string, unknown> | null {
  const trimmed = text.trim();
  if (!trimmed.startsWith('{') || !trimmed.endsWith('}')) return null;
  try {
    const parsed: unknown = JSON.parse(trimmed);
    return isRecord(parsed) ? parsed : null;
  } catch {
    return null;
  }
}

function collectResponsePayloads(
  response: ToolResponseMessageContent | undefined
): { records: Record<string, unknown>[]; contentBlocks: ContentBlock[] } {
  const records: Record<string, unknown>[] = [];
  const contentBlocks: ContentBlock[] = [];
  if (!response || !isRecord(response.toolResult)) {
    return { records, contentBlocks };
  }
  const value = isRecord(response.toolResult.value) ? response.toolResult.value : undefined;
  if (!value || value.isError === true) {
    return { records, contentBlocks };
  }

  const pushBlock = (block: unknown) => {
    if (!isRecord(block) || typeof block.type !== 'string') return;
    contentBlocks.push(block as ContentBlock);
    if (block.type === 'text' && typeof block.text === 'string') {
      const parsed = tryParseJsonRecord(block.text);
      if (parsed) records.push(parsed);
    }
  };

  if (Array.isArray(value.content)) {
    value.content.forEach(pushBlock);
  }

  const structured = value.structuredContent;
  if (typeof structured === 'string') {
    const parsed = tryParseJsonRecord(structured);
    if (parsed) records.push(parsed);
  } else if (isRecord(structured)) {
    if (structured.isError === true) {
      return { records: [], contentBlocks: [] };
    }
    records.push(structured);
    if (isRecord(structured.structuredContent)) {
      records.push(structured.structuredContent);
    }
    if (Array.isArray(structured.content)) {
      structured.content.forEach(pushBlock);
    }
  }

  const expanded: Record<string, unknown>[] = [];
  for (const rec of records) {
    expanded.push(rec);
    if (isRecord(rec.task)) {
      expanded.push(rec.task);
    }
  }

  return { records: expanded, contentBlocks };
}

function documentTarget(record: Record<string, unknown>): CadViewTarget | undefined {
  const doc = isRecord(record.document) ? record.document : undefined;
  const documentId = doc?.id ?? record.document_id;
  const revision = doc?.revision ?? record.revision;
  if (typeof documentId !== 'string' || !documentId.trim()) return;
  return {
    documentId,
    ...(typeof revision === 'number' && Number.isSafeInteger(revision) && revision > 0 ? { revision } : {}),
  };
}

function modelTarget(items: readonly DeliverableItem[]): CadViewTarget | undefined {
  for (let i = items.length - 1; i >= 0; i--) {
    const item = items[i];
    if (item.kind !== 'geometry') continue;
    const precise = /^(?:step|stp|iges|igs|brep|brp)$/i;
    if (!item.cad && !precise.test(fileExtension(item.path)) && !precise.test(item.format)) continue;
    // Older portable receipts only contain the revision-addressed STEP path.
    const stem = projectFileName(item.path).replace(/\.[^.]+$/, '');
    const version = /(?:^|\/)\.revisions\//i.test(item.path) && /^(.*)-r([1-9]\d{0,14})$/i.exec(stem);
    return {
      ...(version ? { name: version[1], revision: Number(version[2]) } : { name: stem }),
      ...item.cad,
    };
  }
  return undefined;
}

export function extractTurnDeliverables(
  responses: readonly (ToolResponseMessageContent | undefined)[],
  galleryImages?: readonly GalleryImage[]
): DeliverableItem[] {
  const byKey = new Map<string, DeliverableItem>();

  const upsert = (candidate: {
    rawPath: string;
    name?: unknown;
    kind?: unknown;
    format?: unknown;
    sizeBytes?: unknown;
    cad?: CadViewTarget;
    previewSrc?: string;
  }) => {
    const normalized = normalizeDeliverablePath(candidate.rawPath);
    if (!normalized) return;
    const kind = inferDeliverableKind(normalized, candidate.kind);
    if (!kind) return;
    const key = normalized.toLowerCase();
    const existing = byKey.get(key);
    const name =
      typeof candidate.name === 'string' && candidate.name.trim()
        ? projectFileName(candidate.name.trim())
        : (existing?.name ?? projectFileName(normalized));
    const sizeBytes =
      typeof candidate.sizeBytes === 'number' &&
      Number.isFinite(candidate.sizeBytes) &&
      candidate.sizeBytes > 0
        ? candidate.sizeBytes
        : existing?.sizeBytes;
    const cad = kind === 'geometry' ? candidate.cad ?? existing?.cad : undefined;
    byKey.set(key, {
      ...(cad ? { cad } : {}),
      path: normalized,
      name,
      kind,
      format: inferFormatLabel(normalized, candidate.format ?? existing?.format),
      ...(sizeBytes !== undefined ? { sizeBytes } : {}),
      ...(candidate.previewSrc ?? existing?.previewSrc
        ? { previewSrc: candidate.previewSrc ?? existing?.previewSrc }
        : {}),
    });
  };

  for (const response of responses) {
    const { records, contentBlocks } = collectResponsePayloads(response);
    for (const rec of records) {
      const cad = documentTarget(rec);
      if (Array.isArray(rec.deliverable_files)) {
        for (const entry of rec.deliverable_files) {
          if (!isRecord(entry) || typeof entry.path !== 'string') continue;
          upsert({
            rawPath: entry.path,
            name: entry.name,
            kind: entry.kind,
            format: entry.format,
            sizeBytes: entry.size_bytes,
            cad: documentTarget(entry) ?? (entry.path !== rec.mesh_path ? cad : undefined),
          });
        }
      }
      for (const fallbackKey of [
        'export_path',
        'mesh_path',
        'image_source_path',
        'output_path',
        'file_path',
      ]) {
        const raw = rec[fallbackKey];
        if (typeof raw === 'string' && raw.trim()) {
          upsert({ rawPath: raw, cad: fallbackKey === 'export_path' ? cad : undefined });
        }
      }
    }

    for (const block of contentBlocks) {
      if (block.type === 'image') {
        const metaSource = block._meta?.['particraft/source_path'];
        if (typeof metaSource === 'string' && metaSource.trim()) {
          const previewSrc =
            'data' in block &&
            typeof block.data === 'string' &&
            'mimeType' in block &&
            typeof block.mimeType === 'string'
              ? `data:${block.mimeType};base64,${block.data}`
              : undefined;
          upsert({ rawPath: metaSource, kind: 'image', previewSrc });
        }
      }
    }
  }

  if (galleryImages) {
    for (const image of galleryImages) {
      const candidatePath = image.sourcePath ?? image.src;
      upsert({
        rawPath: candidatePath,
        kind: 'image',
        previewSrc: image.src,
      });
    }
  }

  return [...byKey.values()];
}

export function TurnDeliverables({
  items,
  sessionId: selectedSessionId,
}: {
  items: readonly DeliverableItem[];
  sessionId?: string | null;
}) {
  const intl = useIntl();
  const boundSessionId = useContext(ProjectFileSessionContext);
  const sessionId = selectedSessionId ?? boundSessionId;
  const [previewItem, setPreviewItem] = useState<DeliverableItem | null>(null);
  const [expanded, setExpanded] = useState(false);

  const handleRevealFile = useCallback(
    async (filePath: string) => {
      try {
        if (!sessionId) throw new Error('No conversation');
        const session = await acpGetSessionListItem(sessionId);
        await window.electron.projects.revealFile(session.workingDir, sessionId, filePath);
      } catch {
        await window.electron?.showMessageBox?.({
          type: 'error',
          buttons: ['OK'],
          title: intl.formatMessage(i18n.failedToOpen),
          message: intl.formatMessage(i18n.fileUnavailable),
        });
      }
    },
    [sessionId, intl]
  );

  const handleOpenModelViewport = useCallback(() => {
    window.dispatchEvent(
      new CustomEvent(AppEvents.OPEN_SIMULATION_WORKSPACE, {
        detail: { sessionId: sessionId ?? undefined, tab: 'model', cad: modelTarget(items) },
      })
    );
  }, [items, sessionId]);

  const isPlayableVideoItem = (item: DeliverableItem) =>
    item.kind === 'video' && /\.(mp4|webm|mov|m4v|ogv|ogg)$/i.test(item.path);

  const summary = useMemo(() => {
    let geometryCount = 0;
    let totalBytes = 0;
    let firstPreviewable: DeliverableItem | null = null;
    for (const item of items) {
      if (item.kind === 'geometry') {
        geometryCount += 1;
      } else if (
        (item.kind === 'image' || item.kind === 'gif' || isPlayableVideoItem(item)) &&
        !firstPreviewable
      ) {
        firstPreviewable = item;
      }
      if (
        typeof item.sizeBytes === 'number' &&
        Number.isFinite(item.sizeBytes) &&
        item.sizeBytes > 0
      ) {
        totalBytes += item.sizeBytes;
      }
    }
    return {
      geometryCount,
      firstPreviewable,
      totalSizeLabel: formatDeliverableSize(totalBytes > 0 ? totalBytes : undefined),
    };
  }, [items]);

  if (items.length === 0) return null;

  const hasOverflow = items.length > COLLAPSED_ROW_LIMIT;
  const visibleItems = expanded || !hasOverflow ? items : items.slice(0, COLLAPSED_ROW_LIMIT);
  const hiddenCount = items.length - visibleItems.length;

  return (
    <div className="pt-2.5 pb-1 not-prose" data-testid="turn-deliverables">
      <div className="overflow-hidden rounded-lg border border-border-secondary bg-background-secondary/85 shadow-sm">
        <div className="flex min-h-[34px] items-center justify-between gap-2 border-b border-border-primary px-3 py-1.5">
          <div className="flex min-w-0 items-center gap-2">
            <DeliverableStackIcon className="h-3.5 w-3.5 shrink-0 text-text-secondary" />
            <span className="pc-chat-meta shrink-0 font-medium text-text-primary">
              {intl.formatMessage(i18n.generatedFiles, { count: items.length })}
            </span>
            {summary.totalSizeLabel && (
              <span className="truncate font-mono text-xs leading-[1.45] tabular-nums text-text-secondary">
                · {summary.totalSizeLabel}
              </span>
            )}
          </div>

          <div className="flex shrink-0 items-center gap-1">
            <button
              type="button"
              data-testid="turn-deliverables-open-folder"
              onClick={() => void handleRevealFile(items[0].path)}
              className="inline-flex h-6 items-center gap-1 rounded-md px-2 text-xs leading-[1.45] font-medium text-text-secondary transition-colors hover:bg-background-tertiary/75 hover:text-text-primary"
            >
              <FolderOpen className="h-3 w-3" strokeWidth={1.75} aria-hidden="true" />
              <span>{intl.formatMessage(i18n.openFolder)}</span>
            </button>
            {summary.geometryCount > 0 ? (
              <button
                type="button"
                data-testid="turn-deliverables-view-model"
                onClick={handleOpenModelViewport}
                className="inline-flex h-6 items-center rounded-md border border-border-secondary bg-background-primary px-2 text-xs leading-[1.45] font-medium text-text-primary shadow-hairline transition-colors hover:border-border-tertiary hover:bg-background-tertiary/65"
              >
                {intl.formatMessage(i18n.viewModel)}
              </button>
            ) : summary.firstPreviewable ? (
              <button
                type="button"
                data-testid="turn-deliverables-preview-first"
                onClick={() => setPreviewItem(summary.firstPreviewable)}
                className="inline-flex h-6 items-center rounded-md border border-border-secondary bg-background-primary px-2 text-xs leading-[1.45] font-medium text-text-primary shadow-hairline transition-colors hover:border-border-tertiary hover:bg-background-tertiary/65"
              >
                {intl.formatMessage(i18n.previewImage)}
              </button>
            ) : null}
          </div>
        </div>

        <div className="divide-y divide-border-primary/70 bg-background-primary/55">
          {visibleItems.map((item) => {
            const isPreviewableImage =
              item.kind === 'image' || item.kind === 'gif' || isPlayableVideoItem(item);
            const sizeLabel = formatDeliverableSize(item.sizeBytes);
            const { dir, name } = splitDisplayPath(item.path, item.name);
            const handleRowAction = () => {
              if (isPreviewableImage) {
                setPreviewItem(item);
              } else {
                void handleRevealFile(item.path);
              }
            };
            return (
              <HintTooltip key={item.path} content={item.path} side="top">
                <div
                  data-testid="turn-deliverable-item"
                  data-deliverable-kind={item.kind}
                  onClick={handleRowAction}
                  role="button"
                  tabIndex={0}
                  onKeyDown={(event) => {
                    if (event.key === 'Enter' || event.key === ' ') {
                      event.preventDefault();
                      handleRowAction();
                    }
                  }}
                  className="group flex min-h-[32px] cursor-pointer items-center justify-between gap-2.5 px-3 py-1.5 transition-colors hover:bg-background-tertiary/45 focus-visible:outline-none focus-visible:ring-1 focus-visible:ring-inset focus-visible:ring-ring-primary"
                >
                  <div className="flex min-w-0 flex-1 items-center gap-2">
                    <DeliverableFileIcon
                      kind={item.kind}
                      format={item.format}
                      className="h-4 w-4 shrink-0"
                    />
                    <div className="flex min-w-0 flex-1 items-baseline overflow-hidden">
                      {dir && (
                        <span className="max-w-[45%] shrink truncate font-mono text-xs leading-[1.45] text-text-secondary">
                          {dir}
                        </span>
                      )}
                      <span className="pc-chat-meta min-w-0 truncate font-medium text-text-primary">
                        {name}
                      </span>
                    </div>
                  </div>

                  <div className="flex shrink-0 items-center gap-2.5">
                    <span className="font-mono text-xs leading-[1.45] font-medium tracking-wider text-text-secondary uppercase">
                      {item.format}
                    </span>
                    {sizeLabel && (
                      <span className="font-mono text-xs leading-[1.45] tabular-nums text-text-secondary">
                        {sizeLabel}
                      </span>
                    )}
                    {isPreviewableImage ? (
                      <HintTooltip content={intl.formatMessage(i18n.revealInFolder)} side="top">
                        <button
                          type="button"
                          aria-label={intl.formatMessage(i18n.revealInFolder)}
                          onClick={(event) => {
                            event.stopPropagation();
                            void handleRevealFile(item.path);
                          }}
                          className="inline-flex h-5 w-5 items-center justify-center rounded text-text-secondary transition-colors hover:bg-background-tertiary hover:text-text-primary"
                        >
                          <FolderOpen className="h-3 w-3" strokeWidth={1.75} aria-hidden="true" />
                        </button>
                      </HintTooltip>
                    ) : (
                      <ArrowUpRight
                        className="h-3.5 w-3.5 shrink-0 text-text-secondary transition-all group-hover:translate-x-[1px] group-hover:-translate-y-[1px] group-hover:text-text-primary"
                        strokeWidth={1.75}
                        aria-hidden="true"
                      />
                    )}
                  </div>
                </div>
              </HintTooltip>
            );
          })}
        </div>

        {hasOverflow && (
          <div className="border-t border-border-primary bg-background-secondary/60">
            <button
              type="button"
              data-testid="turn-deliverables-toggle"
              aria-expanded={expanded}
              onClick={() => setExpanded((prev) => !prev)}
              className="flex w-full items-center gap-1.5 px-3 py-1.5 text-xs leading-[1.45] font-medium text-text-secondary transition-colors hover:bg-background-tertiary/55 hover:text-text-primary"
            >
              <span>
                {expanded
                  ? intl.formatMessage(i18n.collapseFiles)
                  : intl.formatMessage(i18n.showMoreFiles, { count: hiddenCount })}
              </span>
              <ChevronDown
                className={`h-3 w-3 transition-transform duration-150 ${expanded ? 'rotate-180' : ''}`}
                strokeWidth={1.75}
                aria-hidden="true"
              />
            </button>
          </div>
        )}
      </div>

      <Dialog
        open={previewItem !== null}
        onOpenChange={(open) => {
          if (!open) setPreviewItem(null);
        }}
      >
        <DialogContent
          className="max-w-[90vw] border-none bg-transparent p-0 shadow-none sm:max-w-fit [&_[data-slot=dialog-close]]:top-2 [&_[data-slot=dialog-close]]:right-2 [&_[data-slot=dialog-close]]:rounded-full [&_[data-slot=dialog-close]]:bg-black/55 [&_[data-slot=dialog-close]]:p-1.5 [&_[data-slot=dialog-close]]:text-white [&_[data-slot=dialog-close]]:opacity-90"
          overlayProps={{ style: { zIndex: Z_INDEX.OVERLAY } }}
          style={{ zIndex: Z_INDEX.OVERLAY + 1 }}
          aria-describedby={undefined}
        >
          <DialogTitle className="sr-only">{previewItem?.name ?? ''}</DialogTitle>
          {previewItem && (
            <ImagePreview
              src={previewItem.previewSrc ?? previewItem.path}
              sourcePath={previewItem.path}
              alt={previewItem.name}
              sessionId={sessionId}
              variant="lightbox"
            />
          )}
        </DialogContent>
      </Dialog>
    </div>
  );
}
