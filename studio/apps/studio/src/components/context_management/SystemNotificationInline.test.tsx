import { expect, it } from 'vitest';
import { render, screen } from '@testing-library/react';
import { IntlTestWrapper } from '../../i18n/test-utils';
import { SystemNotificationInline } from './SystemNotificationInline';
import type { SystemNotificationContent } from '../../types/message';

it('keeps a confirmed depth change out of the persisted work record', () => {
  render(
    <SystemNotificationInline
      notification={
        {
          notificationType: 'inlineMessage',
          msg: 'DO_NOT_SHOW_RAW',
          data: {
            operation: 'smart_routing',
            routing: {
              policy: 'smart',
              available: true,
              profile: 'deep',
              modelId: 'deepseek-v4-pro',
              thinkingEffort: 'high',
              reason: 'geometry_diagnosis',
              logicalTaskId: 'private-id',
              routeRevision: 3,
              promotionCount: 2,
            },
          },
        } as SystemNotificationContent
      }
    />,
    { wrapper: IntlTestWrapper }
  );
  expect(screen.queryByTestId('smart-routing-notice')).toBeNull();
  expect(screen.queryByText('DO_NOT_SHOW_RAW')).toBeNull();
  expect(screen.queryByText('private-id')).toBeNull();
});

it('does not advertise a pending or malformed smart state as a completed switch', () => {
  render(
    <SystemNotificationInline
      notification={
        {
          notificationType: 'inlineMessage',
          msg: 'DO_NOT_SHOW_RAW',
          data: { operation: 'smart_routing', routing: { policy: 'smart' } },
        } as SystemNotificationContent
      }
    />,
    { wrapper: IntlTestWrapper }
  );
  expect(screen.queryByTestId('smart-routing-notice')).toBeNull();
  expect(screen.queryByText('DO_NOT_SHOW_RAW')).toBeNull();
});

it('does not replay a confirmed middle-depth notice when opening a saved conversation', () => {
  render(
    <SystemNotificationInline
      notification={
        {
          notificationType: 'inlineMessage',
          msg: 'RAW_REFINE_NOTICE',
          data: {
            operation: 'smart_routing',
            routing: {
              policy: 'smart',
              available: true,
              profile: 'refine',
              modelId: 'deepseek-flash',
              thinkingEffort: 'high',
              reason: 'complex_constraints',
              logicalTaskId: 'internal-refine-id',
              routeRevision: 4,
              promotionCount: 1,
            },
          },
        } as SystemNotificationContent
      }
    />,
    { wrapper: IntlTestWrapper }
  );
  expect(screen.queryByTestId('smart-routing-notice')).toBeNull();
  expect(document.body.textContent).not.toContain('RAW_REFINE_NOTICE');
  expect(document.body.textContent).not.toContain('internal-refine-id');
});
