import { fireEvent, render, screen } from '@testing-library/react';
import { expect, it, vi } from 'vitest';
import { CHATGPT_USAGE_URL } from '../../acp/chatGptUsage';
import { IntlTestWrapper } from '../../i18n/test-utils';
import { CreditsExhaustedNotification } from './CreditsExhaustedNotification';

it('offers the ChatGPT usage page when a subscription limit ends the turn', () => {
  const original = window.electron.openExternal;
  const openExternal = vi.fn().mockResolvedValue('opened');
  window.electron.openExternal = openExternal;
  try {
    render(
      <CreditsExhaustedNotification notification={{
        notificationType: 'creditsExhausted',
        msg: 'Please add credits to your account.',
        data: { top_up_url: CHATGPT_USAGE_URL },
      }} />,
      { wrapper: IntlTestWrapper }
    );
    expect(screen.getByText('ChatGPT plan limit reached')).toBeVisible();
    expect(screen.queryByText('Please add credits to your account.')).toBeNull();
    fireEvent.click(screen.getByRole('button', { name: 'Manage usage' }));
    expect(openExternal).toHaveBeenCalledWith(CHATGPT_USAGE_URL);
  } finally {
    window.electron.openExternal = original;
  }
});
