import { act, fireEvent, render, screen } from '@testing-library/react';
import { expect, it, vi } from 'vitest';
import { toast } from 'react-toastify';
import { acpAuthenticateProvider } from '../../../acp/providers';
import { IntlTestWrapper } from '../../../i18n/test-utils';
import HuggingFaceSignInPrompt from './HuggingFaceSignInPrompt';

vi.mock('../../../acp/providers', () => ({
  acpListProviderSecrets: vi.fn().mockResolvedValue([]),
  acpAuthenticateProvider: vi.fn(),
}));

it('only starts on explicit click and keeps the failure on the sign-in form', async () => {
  vi.mocked(acpAuthenticateProvider).mockRejectedValueOnce(new Error('private timeout details'));
  const submit = vi.fn((event: React.FormEvent) => event.preventDefault());
  render(
    <form onSubmit={submit}>
      <HuggingFaceSignInPrompt description="Optional sign-in" />
    </form>,
    {
      wrapper: IntlTestWrapper,
    }
  );
  const button = await screen.findByRole('button', { name: 'Sign in' });
  expect(acpAuthenticateProvider).not.toHaveBeenCalled();
  fireEvent.click(button);
  expect(await screen.findByRole('alert')).toHaveTextContent(
    'Hugging Face sign-in did not complete'
  );
  expect(screen.queryByText('private timeout details')).toBeNull();
  expect(submit).not.toHaveBeenCalled();
});

it('drops the result after leaving settings', async () => {
  let rejectLogin!: (error: Error) => void;
  vi.mocked(acpAuthenticateProvider).mockImplementationOnce(
    () =>
      new Promise((_, reject) => {
        rejectLogin = reject;
      })
  );
  const toastError = vi.spyOn(toast, 'error');
  const view = render(<HuggingFaceSignInPrompt description="Optional sign-in" />, {
    wrapper: IntlTestWrapper,
  });
  fireEvent.click(await screen.findByRole('button', { name: 'Sign in' }));
  view.unmount();
  await act(async () => rejectLogin(new Error('OAuth flow timed out')));
  expect(toastError).not.toHaveBeenCalled();
  toastError.mockRestore();
});
