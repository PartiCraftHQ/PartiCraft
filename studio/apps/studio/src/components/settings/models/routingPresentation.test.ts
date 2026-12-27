import { describe, expect, it } from 'vitest';
import { routingProfileMessage, upgradeReceipt, upgradeTarget } from './routingPresentation';

describe('routing profile presentation', () => {
  it('labels active thinking levels and distinguishes legacy off', () => {
    expect(routingProfileMessage('refine')).toEqual({
      id: 'smartRouting.refine',
      defaultMessage: 'Medium',
    });
    expect(routingProfileMessage('quick').defaultMessage).toBe('Off');
    expect(routingProfileMessage('analyze').defaultMessage).toBe('Low');
    expect(routingProfileMessage('deep').defaultMessage).toBe('High');
    expect(routingProfileMessage(null).defaultMessage).toBe('Ready');
  });

  it('accepts a Refine target while still rejecting manual and future profiles', () => {
    expect(upgradeTarget('refine')).toBe('refine');
    for (const target of ['future', 'manual', 'REFINE', undefined, {}, null])
      expect(upgradeTarget(target)).toBeNull();
  });

  it('keeps a queued Refine request distinct from a completed handoff', () => {
    expect(upgradeReceipt({ status: 'queued', target: 'refine' }, [])).toEqual({
      queued: true,
      target: 'refine',
    });
    expect(
      upgradeReceipt(undefined, [
        { type: 'text', text: JSON.stringify({ status: 'queued', target: 'refine' }) },
      ])
    ).toEqual({ queued: true, target: 'refine' });
    expect(upgradeReceipt({ status: 'applied', target: 'refine' }, []).queued).toBe(false);
    expect(upgradeReceipt({ status: 'queued', target: 'future' }, []).target).toBeNull();
  });
});
