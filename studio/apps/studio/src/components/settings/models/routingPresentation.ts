import { defineMessages } from '../../../i18n';
import type { RoutingProfile, RoutingReason } from '../../../types/smartRouting';

export const routingMessages = defineMessages({
  smart: { id: 'smartRouting.smart', defaultMessage: 'Smart' },
  displayName: { id: 'smartRouting.displayName', defaultMessage: 'Prism' },
  modeDescription: {
    id: 'smartRouting.modeDescription',
    defaultMessage: 'Smart mode · Automatically adjusts the model and thinking depth for the task.',
  },
  imageDelegation: {
    id: 'smartRouting.imageDelegation',
    defaultMessage: 'Flash reads image details; the current model handles the analysis.',
  },
  adjustDepth: { id: 'smartRouting.adjustDepth', defaultMessage: 'Adjust analysis depth' },
  handoffExecution: {
    id: 'smartRouting.handoffExecution',
    defaultMessage: 'Hand off execution plan',
  },
  handoffSource: { id: 'smartRouting.handoffSource', defaultMessage: 'Source' },
  handoffConstraints: { id: 'smartRouting.handoffConstraints', defaultMessage: 'Constraints' },
  handoffSteps: { id: 'smartRouting.handoffSteps', defaultMessage: 'Steps' },
  handoffChecks: { id: 'smartRouting.handoffChecks', defaultMessage: 'Checks' },
  requested: { id: 'smartRouting.requested', defaultMessage: 'Requested' },
  awaitingHandoff: {
    id: 'smartRouting.awaitingHandoff',
    defaultMessage: 'Requested; waiting for the current operations to finish before handoff.',
  },
  handoffUnconfirmed: {
    id: 'smartRouting.handoffUnconfirmed',
    defaultMessage: 'No handoff has been confirmed.',
  },
  description: {
    id: 'smartRouting.description',
    defaultMessage: 'Adjusts the model and thinking depth for the task.',
  },
  pickerDescription: {
    id: 'smartRouting.pickerDescription',
    defaultMessage: 'Use smart routing or choose a fixed model.',
  },
  manual: { id: 'smartRouting.manual', defaultMessage: 'Fixed model' },
  quick: { id: 'smartRouting.quick', defaultMessage: 'Off' },
  analyze: { id: 'smartRouting.analyze', defaultMessage: 'Low' },
  refine: { id: 'smartRouting.refine', defaultMessage: 'Medium' },
  deep: { id: 'smartRouting.deep', defaultMessage: 'High' },
  ready: { id: 'smartRouting.ready', defaultMessage: 'Ready' },
  current: { id: 'smartRouting.current', defaultMessage: 'Currently using {model}' },
  analysisReason: {
    id: 'smartRouting.analysisReason',
    defaultMessage: 'Further analysis is needed',
  },
  constraintsReason: {
    id: 'smartRouting.constraintsReason',
    defaultMessage: 'The task has complex constraints',
  },
  geometryReason: {
    id: 'smartRouting.geometryReason',
    defaultMessage: 'The geometry result needs closer review',
  },
  applied: {
    id: 'smartRouting.applied',
    defaultMessage: 'Thinking depth updated',
  },
});

export function routingProfileMessage(profile: RoutingProfile | null) {
  return profile ? routingMessages[profile] : routingMessages.ready;
}

export function routingReasonMessage(reason: RoutingReason | null) {
  switch (reason) {
    case 'analysis_needed':
      return routingMessages.analysisReason;
    case 'complex_constraints':
      return routingMessages.constraintsReason;
    case 'geometry_diagnosis':
      return routingMessages.geometryReason;
    default:
      return routingMessages.description;
  }
}

export function upgradeTarget(value: unknown): RoutingProfile | null {
  return value === 'quick' || value === 'analyze' || value === 'refine' || value === 'deep'
    ? value
    : null;
}

export function upgradeReason(value: unknown): RoutingReason | null {
  return value === 'analysis_needed' ||
    value === 'complex_constraints' ||
    value === 'geometry_diagnosis'
    ? value
    : null;
}

/** A tool receipt confirms only the request, never a completed route change. */
export function upgradeReceipt(
  structured: unknown,
  results: readonly { type: string; text?: unknown }[]
) {
  let value = structured;
  if (value === undefined) {
    const receipt = results.find((result) => result.type === 'text');
    if (typeof receipt?.text === 'string') {
      try {
        value = JSON.parse(receipt.text);
      } catch {
        /* Unknown receipts stay unconfirmed. */
      }
    }
  }
  const data =
    value && typeof value === 'object' && !Array.isArray(value)
      ? (value as Record<string, unknown>)
      : {};
  return { queued: data.status === 'queued', target: upgradeTarget(data.target) };
}
