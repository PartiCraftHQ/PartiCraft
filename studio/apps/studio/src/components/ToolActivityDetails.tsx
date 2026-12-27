import { useState, type ReactNode } from 'react';
import { ChevronRight } from 'lucide-react';
import { defineMessages, useIntl } from '../i18n';
import { MarkdownLink } from './MarkdownContent';
import { HintTooltip } from './ui/Tooltip';
import { MessageLinkIcon } from './MessageLinkIcon';
import type { ContentBlock } from '../types/message';
import type { ToolActivityStatus } from './toolActivityStatus';
import {
  nativeExecutionDiagnostic,
  nativeExecutionMessages,
} from '../geometry/nativeExecutionMessages';
import {
  routingMessages,
  routingProfileMessage,
  routingReasonMessage,
  upgradeReceipt,
  upgradeReason,
  upgradeTarget,
} from './settings/models/routingPresentation';

const i18n = defineMessages({
  action: { id: 'workDetails.action', defaultMessage: 'Action' },
  target: { id: 'workDetails.target', defaultMessage: 'Target' },
  result: { id: 'workDetails.result', defaultMessage: 'Result' },
  files: { id: 'workDetails.files', defaultMessage: 'Related files' },
  technical: { id: 'workDetails.technical', defaultMessage: 'Technical details' },
  failure: {
    id: 'workDetails.failure',
    defaultMessage:
      'This operation could not finish. The original diagnostic is available in technical details.',
  },
  running: { id: 'workDetails.running', defaultMessage: 'This operation is running.' },
  unconfirmed: {
    id: 'workDetails.unconfirmed',
    defaultMessage: 'No complete result received.',
  },
  background: {
    id: 'workDetails.background',
    defaultMessage: 'The background task has started and is still running.',
  },
  resourceConfirmation: {
    id: 'workDetails.resourceConfirmation',
    defaultMessage:
      'Resources are insufficient. The task settings are saved; waiting for your decision.',
  },
  resourceMonitoring: {
    id: 'workDetails.resourceMonitoring',
    defaultMessage:
      'Monitoring resources as requested. The task will continue when enough capacity is available.',
  },
  resourceResuming: {
    id: 'workDetails.resourceResuming',
    defaultMessage:
      'The resume request was accepted; checking resources and the saved source version.',
  },
  resourceReason: { id: 'workDetails.resourceReason', defaultMessage: 'Reason' },
  nativeReleased: {
    id: 'workDetails.nativeReleased',
    defaultMessage: 'The modeling process has exited. The task settings are preserved.',
  },
  toolDefinitions: {
    id: 'workDetails.toolDefinitions',
    defaultMessage: 'Loaded {count} tool definitions.',
  },
  toolCatalog: { id: 'workDetails.toolCatalog', defaultMessage: 'Found {count} available tools.' },
  interfaceDocumentation: {
    id: 'workDetails.interfaceDocumentation',
    defaultMessage: 'Interface documentation',
  },
  cells: { id: 'workDetails.cells', defaultMessage: 'Grid cells' },
  nodes: { id: 'workDetails.nodes', defaultMessage: 'Grid nodes' },
  particles: { id: 'workDetails.particles', defaultMessage: 'Interior particles' },
  volumeError: { id: 'workDetails.volumeError', defaultMessage: 'Relative volume error' },
  sourceVolume: { id: 'workDetails.sourceVolume', defaultMessage: 'Source volume' },
  particleVolume: { id: 'workDetails.particleVolume', defaultMessage: 'Particle volume' },
  absoluteVolumeError: {
    id: 'workDetails.absoluteVolumeError',
    defaultMessage: 'Absolute volume error',
  },
  numericBindings: { id: 'workNumeric.bindings', defaultMessage: 'Variables' },
  numericExpressions: { id: 'workNumeric.expressions', defaultMessage: 'Expressions' },
  numericPartial: {
    id: 'workNumeric.partial',
    defaultMessage:
      'Some expressions could not be evaluated. Other returned results are preserved.',
  },
  numericTrue: { id: 'workNumeric.true', defaultMessage: 'True' },
  numericFalse: { id: 'workNumeric.false', defaultMessage: 'False' },
  numericError: {
    id: 'workNumeric.error',
    defaultMessage: 'This expression could not be evaluated. See technical details.',
  },
  numericDivisionByZero: { id: 'workNumeric.divisionByZero', defaultMessage: 'Division by zero.' },
  numericInvalidNumber: {
    id: 'workNumeric.invalidNumber',
    defaultMessage: 'A numeric value is required.',
  },
  numericNonFinite: {
    id: 'workNumeric.nonFinite',
    defaultMessage: 'The value is outside the finite numeric range.',
  },
  numericInvalidExpression: {
    id: 'workNumeric.invalidExpression',
    defaultMessage: 'The expression is invalid or unsupported.',
  },
  numericBudget: {
    id: 'workNumeric.budget',
    defaultMessage: 'The expression exceeds the calculation limit.',
  },
  numericInvalidBoolean: {
    id: 'workNumeric.invalidBoolean',
    defaultMessage: 'Boolean operations require explicit comparisons or boolean results.',
  },
  numericUnknownName: {
    id: 'workNumeric.unknownName',
    defaultMessage: 'Unknown variable or unsuccessful earlier expression.',
  },
  numericDomain: {
    id: 'workNumeric.domain',
    defaultMessage: 'The operation is outside its finite real numeric domain.',
  },
  visionImage: { id: 'workVision.image', defaultMessage: 'Image {number}' },
  visionImages: { id: 'workVision.images', defaultMessage: 'Images' },
  visionFocus: { id: 'workVision.focus', defaultMessage: 'Focus' },
  visionOutline: { id: 'workVision.outline', defaultMessage: 'Outline' },
  visionAnnotations: { id: 'workVision.annotations', defaultMessage: 'Visible dimensions' },
  visionCircles: { id: 'workVision.circles', defaultMessage: 'Circles and arcs' },
  visionLines: { id: 'workVision.lines', defaultMessage: 'Hidden and center lines' },
  visionOtherText: { id: 'workVision.otherText', defaultMessage: 'Other visible text' },
  visionUncertainties: { id: 'workVision.uncertainties', defaultMessage: 'Uncertainties' },
  visionPublicText: { id: 'workVision.publicText', defaultMessage: 'Observation text' },
  visionFailed: {
    id: 'workVision.failed',
    defaultMessage: 'Image reading did not finish. See technical details.',
  },
  visionInvalidArguments: {
    id: 'workVision.invalidArguments',
    defaultMessage: 'The image references or focus are invalid.',
  },
  visionUnavailable: {
    id: 'workVision.unavailable',
    defaultMessage: 'The original image is unavailable. Please provide it again.',
  },
  visionReaderUnavailable: {
    id: 'workVision.readerUnavailable',
    defaultMessage: 'The image-reading model is unavailable.',
  },
  visionCancelled: { id: 'workVision.cancelled', defaultMessage: 'Image reading was cancelled.' },
  visionInterrupted: {
    id: 'workVision.interrupted',
    defaultMessage: 'Image reading stopped following new guidance.',
  },
  visionStale: {
    id: 'workVision.stale',
    defaultMessage: 'The task scope changed; this image-reading request is no longer current.',
  },
  visionDenied: {
    id: 'workVision.denied',
    defaultMessage: 'Permission to read the image was not granted.',
  },
});

const object = (value: unknown): Record<string, unknown> =>
  typeof value === 'object' && value !== null && !Array.isArray(value)
    ? (value as Record<string, unknown>)
    : {};
const text = (value: unknown) => (typeof value === 'string' ? value.trim() : '');
function basename(path: string) {
  const name = path.replace(/\\/g, '/').split('/').at(-1) ?? path;
  try {
    return decodeURIComponent(name);
  } catch {
    return name;
  }
}
function readable(value: unknown, chinese: boolean) {
  const candidate = text(value);
  if (
    !candidate ||
    candidate.startsWith('{') ||
    candidate.startsWith('[') ||
    /Traceback|\n\s*at\s/.test(candidate)
  )
    return '';
  if (chinese && !/[\u3400-\u9fff]/.test(candidate)) return '';
  return candidate.length > 240 ? `${candidate.slice(0, 240)}…` : candidate;
}

function numericErrorMessage(code: unknown) {
  switch (code) {
    case 'invalid_number':
      return i18n.numericInvalidNumber;
    case 'non_finite':
      return i18n.numericNonFinite;
    case 'invalid_expression':
      return i18n.numericInvalidExpression;
    case 'budget_exceeded':
      return i18n.numericBudget;
    case 'invalid_boolean':
      return i18n.numericInvalidBoolean;
    case 'unknown_name':
      return i18n.numericUnknownName;
    case 'division_by_zero':
      return i18n.numericDivisionByZero;
    case 'numeric_domain':
      return i18n.numericDomain;
    default:
      return i18n.numericError;
  }
}

const strings = (value: unknown): value is string[] =>
  Array.isArray(value) && value.every((item) => typeof item === 'string');
interface ImageObservationView {
  visible_label: string;
  outline: string;
  dimension_annotations: string[];
  circles_or_arcs: string[];
  hidden_or_center_lines: string[];
}
function observationView(value: unknown): value is ImageObservationView {
  const item = object(value);
  return (
    typeof item.visible_label === 'string' &&
    typeof item.outline === 'string' &&
    strings(item.dimension_annotations) &&
    strings(item.circles_or_arcs) &&
    strings(item.hidden_or_center_lines)
  );
}
function imageFailureMessage(code: unknown) {
  switch (code) {
    case 'invalid_arguments':
      return i18n.visionInvalidArguments;
    case 'image_unavailable':
      return i18n.visionUnavailable;
    case 'reader_unavailable':
      return i18n.visionReaderUnavailable;
    case 'prompt_cancelled':
      return i18n.visionCancelled;
    case 'guidance_interrupted':
      return i18n.visionInterrupted;
    case 'stale_scope':
      return i18n.visionStale;
    case 'tool_denied':
      return i18n.visionDenied;
    default:
      return i18n.visionFailed;
  }
}
function imageFormat(value: unknown) {
  switch (value) {
    case 'image/png':
      return 'PNG';
    case 'image/jpeg':
      return 'JPEG';
    case 'image/webp':
      return 'WEBP';
    case 'image/gif':
      return 'GIF';
    case 'image/bmp':
      return 'BMP';
    case 'image/tiff':
      return 'TIFF';
    case 'image/svg+xml':
      return 'SVG';
    default:
      return '';
  }
}

/** Public facts only. Source code, IDs, hashes, arrays and logs stay one level deeper. */
export function ToolActivityDetails({
  enabled = true,
  action,
  name,
  args,
  structured,
  results,
  status,
  notice,
  media,
  evidence,
  children,
}: {
  enabled?: boolean;
  action: string;
  name: string;
  args: Record<string, unknown>;
  structured: unknown;
  results: ContentBlock[];
  status: ToolActivityStatus;
  notice?: string;
  media?: ReactNode;
  evidence?: ReactNode;
  children: ReactNode;
}) {
  const intl = useIntl();
  const [technical, setTechnical] = useState(false);
  if (!enabled)
    return (
      <>
        {media}
        {children}
      </>
    );
  const chinese = intl.locale.startsWith('zh');
  const operation = name.split('__').at(-1) ?? name;
  const isUpgrade = operation === 'request_model_upgrade';
  const isHandoff = operation === 'handoff_execution';
  const isRouting = isUpgrade || isHandoff;
  const isNumeric = operation === 'evaluate_numeric_expressions';
  const isVision = operation === 'inspect_image';
  const upgrade = isRouting ? upgradeReceipt(structured, results) : null;
  const upgradeProfile = upgrade?.target ?? upgradeTarget(args.target);
  const reason = isUpgrade ? upgradeReason(args.reason) : null;
  const upgradeSummary = isRouting
    ? intl.formatMessage(
        status === 'error'
          ? i18n.failure
          : status === 'loading'
            ? i18n.running
            : status === 'success' && upgrade?.queued
              ? routingMessages.awaitingHandoff
              : routingMessages.handoffUnconfirmed
      )
    : '';
  const discovery = ['search_tools', 'load_tool_schemas'].includes(operation);
  let data = object(structured);
  if ((discovery || isNumeric || isVision) && structured === undefined) {
    const receipts =
      isNumeric || isVision
        ? results
        : results.filter((result) => result.type === 'text').slice(0, 1);
    for (const receipt of receipts) {
      if (receipt.type !== 'text') continue;
      try {
        const parsed = object(JSON.parse(receipt.text));
        if (Object.keys(parsed).length) {
          data = parsed;
          break;
        }
      } catch {
        /* Keep unknown results unconfirmed. */
      }
    }
  }
  const visionReceipt = isVision && data.operation === 'inspect_image';
  const visionObservation = object(data.literal_observation);
  const visionViews =
    visionReceipt &&
    status === 'success' &&
    data.status === 'completed' &&
    Array.isArray(visionObservation.views) &&
    visionObservation.views.every(observationView) &&
    strings(visionObservation.other_visible_text) &&
    strings(visionObservation.uncertainties)
      ? (visionObservation.views as ImageObservationView[])
      : null;
  const visionPublic =
    visionReceipt &&
    status === 'success' &&
    data.status === 'unstructured_observation' &&
    typeof visionObservation.public_text === 'string' &&
    strings(visionObservation.uncertainties)
      ? visionObservation.public_text
      : null;
  const visionVisible = visionViews !== null || visionPublic !== null;
  const visionSources =
    isVision && Array.isArray(data.source_images)
      ? data.source_images.map(object)
      : isVision && strings(args.image_ids)
        ? args.image_ids.map(() => ({}) as Record<string, unknown>)
        : [];
  const visionSummary =
    isVision && !visionVisible
      ? intl.formatMessage(
          visionReceipt && data.status === 'cancelled'
            ? i18n.visionCancelled
            : visionReceipt && data.status === 'stale'
              ? i18n.visionStale
              : status === 'error' || (visionReceipt && data.status === 'failed')
                ? imageFailureMessage(object(data.error).code)
                : status === 'loading'
                  ? i18n.running
                  : i18n.unconfirmed
        )
      : '';
  const numericBindings = isNumeric
    ? Object.entries(object(args.bindings)).filter(
        (entry): entry is [string, number] =>
          typeof entry[1] === 'number' && Number.isFinite(entry[1])
      )
    : [];
  const numericResults = isNumeric
    ? (Array.isArray(data.results)
        ? data.results
        : Array.isArray(args.expressions)
          ? args.expressions
          : []
      )
        .map(object)
        .map((entry): Record<string, unknown> =>
          Array.isArray(data.results) ? entry : { name: entry.name, expression: entry.expression }
        )
        .filter((entry) => typeof entry.name === 'string' && typeof entry.expression === 'string')
    : [];
  const hasNumericValue = (value: unknown) =>
    typeof value === 'boolean' || (typeof value === 'number' && Number.isFinite(value));
  const numericComplete =
    status === 'success' &&
    data.ok === true &&
    data.status === 'completed' &&
    Array.isArray(data.results) &&
    numericResults.length === data.results.length &&
    numericResults.every((entry) => hasNumericValue(entry.value) && !entry.error);
  const numericSummary =
    isNumeric && !numericComplete
      ? intl.formatMessage(
          data.status === 'partial_error'
            ? i18n.numericPartial
            : status === 'error'
              ? i18n.failure
              : status === 'loading'
                ? i18n.running
                : i18n.unconfirmed
        )
      : '';
  const task = object(data.task);
  const diagnostic = object(task.diagnostic ?? data.diagnostic);
  const nativeDiagnostic = nativeExecutionDiagnostic(diagnostic.code);
  const showDiagnostic =
    nativeDiagnostic &&
    (status === 'error' ||
      ['failed', 'cancelled'].includes(text(task.status)) ||
      ['NATIVE_WORKER_CONFLICT', 'NATIVE_INLINE_UNRESPONSIVE'].includes(text(diagnostic.code)));
  const discrete = object(data.discretization);
  const grid = object(discrete.grid);
  const particles = object(discrete.particles);
  const validation = object(discrete.validation);
  const siUnits = discrete.units === 'm';
  const discoverySummary =
    discovery && status === 'success'
      ? Array.isArray(data.loaded) && data.status === 'loaded'
        ? intl.formatMessage(i18n.toolDefinitions, { count: data.loaded.length })
        : Array.isArray(data.matches)
          ? intl.formatMessage(i18n.toolCatalog, { count: data.matches.length })
          : ''
      : '';
  const isResource =
    ['load', 'load_skill', 'read'].includes(operation) ||
    (operation === 'text_editor' && args.command === 'view');
  const background = ['queued', 'running', 'pending', 'starting'].includes(text(task.status));
  const resourceWait = object(data.resource_wait);
  const resourceState = text(resourceWait.state);
  const resourceSummary =
    resourceState === 'awaiting_confirmation'
      ? i18n.resourceConfirmation
      : resourceState === 'monitoring'
        ? i18n.resourceMonitoring
        : ['checking', 'resume_requested'].includes(resourceState)
          ? i18n.resourceResuming
          : undefined;
  const reported = readable(
    status === 'error' ? data.error || data.summary : data.summary,
    chinese
  );
  const redundant =
    status === 'success' &&
    (isNumeric ||
      isVision ||
      /^(?:本次操作已完成|操作已完成|已完成|operation completed|completed|done)[。.!！]?$/i.test(
        reported
      ));
  const summary =
    visionSummary ||
    numericSummary ||
    upgradeSummary ||
    discoverySummary ||
    notice ||
    (showDiagnostic ? intl.formatMessage(nativeDiagnostic) : '') ||
    (resourceSummary ? intl.formatMessage(resourceSummary) : '') ||
    (background && status === 'success' ? intl.formatMessage(i18n.background) : '') ||
    (redundant ? '' : reported) ||
    (status === 'success'
      ? ''
      : intl.formatMessage(
          status === 'error' ? i18n.failure : status === 'loading' ? i18n.running : i18n.unconfirmed
        ));
  const targetPath = text(args.path) || text(args.source_path) || text(args.uri);
  const interfaceReference =
    operation === 'load_skill' ||
    (isResource && (/^skill:\/\//i.test(targetPath) || /(?:^|[\\/])SKILL\.md$/i.test(targetPath)));
  const plan = isHandoff ? object(args.plan) : {};
  const planRows = [
    [routingMessages.handoffSource, text(plan.source) ? [text(plan.source)] : []],
    [routingMessages.handoffConstraints, strings(plan.constraints) ? plan.constraints : []],
    [routingMessages.handoffSteps, strings(plan.steps) ? plan.steps : []],
    [routingMessages.handoffChecks, strings(plan.checks) ? plan.checks : []],
  ] as const;
  const target = isRouting
    ? upgradeProfile
      ? intl.formatMessage(routingProfileMessage(upgradeProfile))
      : ''
    : interfaceReference
      ? intl.formatMessage(i18n.interfaceDocumentation)
      : targetPath
        ? basename(targetPath)
        : text(args.skill_name) ||
          text(args.name) ||
          text(args.object_name) ||
          text(args.document_name) ||
          (Array.isArray(args.object_names)
            ? args.object_names.filter((v) => typeof v === 'string').join('、')
            : '') ||
          readable(args.title, chinese);
  const facts = [
    [i18n.cells, grid.cell_count],
    [i18n.nodes, grid.node_count],
    [i18n.particles, particles.count ?? data.particle_count],
  ] as const;
  const files: { name: string; path: string; uri?: string; description?: string }[] = [];
  for (const result of results) {
    if (result.type === 'resource_link') {
      files.push({
        name: result.title || result.name || basename(result.uri),
        path: result.uri,
        uri: result.uri,
        description: typeof result.description === 'string' ? result.description : undefined,
      });
    }
  }
  for (const path of [
    discrete.manifest_path,
    object(data.source_asset).path,
    object(data.document).path,
  ])
    if (typeof path === 'string' && path && !files.some((file) => file.path === path))
      files.push({ name: basename(path), path });
  return (
    <div
      className="ml-0 my-1 rounded-lg border border-border-primary/70 bg-background-secondary/30 px-3 py-2 text-sm"
      data-testid="tool-readable-details"
    >
      <dl className="space-y-1.5">
        <div className="flex gap-3">
          <dt className="w-16 shrink-0 text-text-secondary">{intl.formatMessage(i18n.action)}</dt>
          <dd className="min-w-0 break-words">{action}</dd>
        </div>
        {target && (
          <div className="flex gap-3">
            <dt className="w-16 shrink-0 text-text-secondary">{intl.formatMessage(i18n.target)}</dt>
            <HintTooltip content={targetPath || undefined} side="top">
              <dd className="min-w-0 break-words">{target}</dd>
            </HintTooltip>
          </div>
        )}
        {reason && (
          <div className="flex gap-3">
            <dt className="w-16 shrink-0 text-text-secondary">
              {intl.formatMessage(i18n.resourceReason)}
            </dt>
            <dd className="min-w-0 break-words">
              {intl.formatMessage(routingReasonMessage(reason))}
            </dd>
          </div>
        )}
        {summary && (
          <div className="flex gap-3">
            <dt className="w-16 shrink-0 text-text-secondary">{intl.formatMessage(i18n.result)}</dt>
            <dd className="min-w-0 whitespace-pre-wrap break-words">{summary}</dd>
          </div>
        )}
        {isHandoff &&
          planRows.map(([label, items]) =>
            items.length > 0 ? (
              <div className="flex gap-3" key={label.id}>
                <dt className="w-16 shrink-0 text-text-secondary">{intl.formatMessage(label)}</dt>
                <dd className="min-w-0 space-y-1 break-words">
                  {items.map((item, index) => (
                    <p key={index}>{item}</p>
                  ))}
                </dd>
              </div>
            ) : null
          )}
        {isVision && (
          <>
            {visionSources.length > 0 && (
              <div className="flex gap-3">
                <dt className="w-16 shrink-0 text-text-secondary">
                  {intl.formatMessage(i18n.visionImages)}
                </dt>
                <dd className="min-w-0 break-words">
                  {visionSources
                    .map((source, index) =>
                      [
                        intl.formatMessage(i18n.visionImage, { number: index + 1 }),
                        imageFormat(source.mime_type),
                      ]
                        .filter(Boolean)
                        .join(' · ')
                    )
                    .join('、')}
                </dd>
              </div>
            )}
            {text(args.focus) && (
              <div className="flex gap-3">
                <dt className="w-16 shrink-0 text-text-secondary">
                  {intl.formatMessage(i18n.visionFocus)}
                </dt>
                <dd className="min-w-0 whitespace-pre-wrap break-words">{text(args.focus)}</dd>
              </div>
            )}
            {visionViews?.map((view, index) => (
              <div className="flex gap-3" key={`${index}:${view.visible_label}`}>
                <dt className="w-16 shrink-0 break-words text-text-secondary">
                  {view.visible_label}
                </dt>
                <dd className="min-w-0 space-y-1 break-words" data-testid="image-view-observation">
                  {(
                    [
                      [i18n.visionOutline, view.outline],
                      [i18n.visionAnnotations, view.dimension_annotations.join('；')],
                      [i18n.visionCircles, view.circles_or_arcs.join('；')],
                      [i18n.visionLines, view.hidden_or_center_lines.join('；')],
                    ] as const
                  ).map(
                    ([label, value]) =>
                      value && (
                        <p key={label.id}>
                          <span className="text-text-secondary">{intl.formatMessage(label)}: </span>
                          {value}
                        </p>
                      )
                  )}
                </dd>
              </div>
            ))}
            {visionPublic !== null && (
              <div className="flex gap-3">
                <dt className="w-16 shrink-0 text-text-secondary">
                  {intl.formatMessage(i18n.visionPublicText)}
                </dt>
                <dd className="min-w-0 whitespace-pre-wrap break-words">{visionPublic}</dd>
              </div>
            )}
            {visionViews !== null &&
              strings(visionObservation.other_visible_text) &&
              visionObservation.other_visible_text.length > 0 && (
                <div className="flex gap-3">
                  <dt className="w-16 shrink-0 text-text-secondary">
                    {intl.formatMessage(i18n.visionOtherText)}
                  </dt>
                  <dd className="min-w-0 break-words">
                    {visionObservation.other_visible_text.join('；')}
                  </dd>
                </div>
              )}
            {visionVisible &&
              strings(visionObservation.uncertainties) &&
              visionObservation.uncertainties.length > 0 && (
                <div className="flex gap-3">
                  <dt className="w-16 shrink-0 text-text-secondary">
                    {intl.formatMessage(i18n.visionUncertainties)}
                  </dt>
                  <dd className="min-w-0 space-y-1 break-words">
                    {visionObservation.uncertainties.map((item, index) => (
                      <p key={index}>{item}</p>
                    ))}
                  </dd>
                </div>
              )}
          </>
        )}
        {isNumeric && (
          <>
            {numericBindings.length > 0 && (
              <div className="flex gap-3">
                <dt className="w-16 shrink-0 text-text-secondary">
                  {intl.formatMessage(i18n.numericBindings)}
                </dt>
                <dd className="min-w-0 break-words">
                  {numericBindings.map(([name, value]) => (
                    <div key={name}>
                      {name} = {String(value)}
                    </div>
                  ))}
                </dd>
              </div>
            )}
            {numericResults.length > 0 && (
              <div className="flex gap-3">
                <dt className="w-16 shrink-0 text-text-secondary">
                  {intl.formatMessage(i18n.numericExpressions)}
                </dt>
                <dd
                  className="min-w-0 space-y-1 break-words"
                  data-testid="numeric-expression-results"
                >
                  {numericResults.map((entry, index) => {
                    const error = object(entry.error);
                    const value = entry.error
                      ? intl.formatMessage(numericErrorMessage(error.code))
                      : typeof entry.value === 'boolean'
                        ? intl.formatMessage(entry.value ? i18n.numericTrue : i18n.numericFalse)
                        : typeof entry.value === 'number' && Number.isFinite(entry.value)
                          ? String(entry.value)
                          : intl.formatMessage(i18n.unconfirmed);
                    return (
                      <div
                        key={`${index}:${entry.name}`}
                        className={entry.error ? 'text-text-danger' : undefined}
                      >
                        {String(entry.name)}: {String(entry.expression)} = {value}
                      </div>
                    );
                  })}
                </dd>
              </div>
            )}
          </>
        )}
        {resourceSummary && readable(resourceWait.reason, chinese) && (
          <div className="flex gap-3">
            <dt className="w-16 shrink-0 text-text-secondary">
              {intl.formatMessage(i18n.resourceReason)}
            </dt>
            <dd className="min-w-0 whitespace-pre-wrap break-words">
              {readable(resourceWait.reason, chinese)}
            </dd>
          </div>
        )}
        {resourceSummary && resourceWait.native_child_released === true && (
          <div className="text-text-secondary">{intl.formatMessage(i18n.nativeReleased)}</div>
        )}
        {diagnostic.code === 'NATIVE_INLINE_UNRESPONSIVE' && (
          <div className="text-text-secondary">
            {intl.formatMessage(nativeExecutionMessages.unsavedWarning)}
          </div>
        )}
        {facts.map(
          ([label, value]) =>
            typeof value === 'number' &&
            Number.isFinite(value) &&
            value >= 0 && (
              <div className="flex gap-3" key={label.id}>
                <dt className="w-16 shrink-0 text-text-secondary">{intl.formatMessage(label)}</dt>
                <dd className="tabular-nums">{intl.formatNumber(value)}</dd>
              </div>
            )
        )}
        {siUnits &&
          (
            [
              [i18n.sourceVolume, validation.source_exact_volume],
              [i18n.particleVolume, validation.represented_volume],
              [i18n.absoluteVolumeError, validation.volume_absolute_error],
            ] as const
          ).map(
            ([label, value]) =>
              typeof value === 'number' &&
              Number.isFinite(value) &&
              value >= 0 && (
                <div className="flex gap-3" key={label.id}>
                  <dt className="w-16 shrink-0 text-text-secondary">{intl.formatMessage(label)}</dt>
                  <dd className="tabular-nums">
                    {intl.formatNumber(value, {
                      maximumSignificantDigits: 6,
                      notation: value !== 0 && value < 1e-6 ? 'scientific' : 'standard',
                    })}{' '}
                    m³
                  </dd>
                </div>
              )
          )}
        {typeof validation.volume_relative_error === 'number' &&
          Number.isFinite(validation.volume_relative_error) && (
            <div className="flex gap-3">
              <dt className="w-16 shrink-0 text-text-secondary">
                {intl.formatMessage(i18n.volumeError)}
              </dt>
              <dd className="tabular-nums">
                {intl.formatNumber(validation.volume_relative_error, {
                  style: 'percent',
                  ...(validation.volume_relative_error > 0 &&
                  validation.volume_relative_error < 1e-6
                    ? { notation: 'scientific', maximumSignificantDigits: 3 }
                    : { maximumFractionDigits: 2 }),
                })}
              </dd>
            </div>
          )}
      </dl>
      {evidence}
      {media && (
        <div className="mt-2 space-y-2 border-t border-border-primary/60 pt-2">{media}</div>
      )}
      {files.length > 0 && (
        <div className="mt-2 border-t border-border-primary/60 pt-2">
          <p className="text-text-secondary">{intl.formatMessage(i18n.files)}</p>
          <ul className="space-y-1">
            {files.slice(0, 6).map((file) => (
              <li key={file.path} className="min-w-0" title={file.path}>
                <div className="flex min-w-0 items-center gap-2">
                  <MessageLinkIcon
                    target={file.uri || file.path}
                    label={file.name}
                    size={14}
                    className="shrink-0"
                  />
                  {file.uri ? (
                    <MarkdownLink
                      href={file.uri}
                      showIcon={false}
                      className="truncate underline underline-offset-2"
                    >
                      {file.name}
                    </MarkdownLink>
                  ) : (
                    <span className="truncate">{file.name}</span>
                  )}
                </div>
                {file.description && (
                  <p className="ml-5 mt-0.5 whitespace-pre-wrap break-words text-xs text-text-secondary">
                    {file.description}
                  </p>
                )}
              </li>
            ))}
          </ul>
        </div>
      )}
      <button
        type="button"
        aria-expanded={technical}
        onClick={() => setTechnical((value) => !value)}
        className="mt-2 flex items-center gap-1 py-1 text-xs text-text-secondary hover:text-text-primary"
      >
        <ChevronRight
          aria-hidden="true"
          className={`size-3 transition-transform ${technical ? 'rotate-90' : ''}`}
        />
        {intl.formatMessage(i18n.technical)}
      </button>
      {technical && (
        <div
          className="mt-1 border-t border-border-primary pt-1"
          data-testid="tool-technical-details"
        >
          {children}
        </div>
      )}
    </div>
  );
}
