import { cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react';
import { afterEach, expect, it, vi } from 'vitest';
import { IntlTestWrapper } from '../../i18n/test-utils';
import { SearchView } from './SearchView';

afterEach(cleanup);

it('opens a functional history filter from its visible action and retains Ctrl+F', async () => {
  const onSearch = vi.fn();
  const view = (openRequest: number) => (
    <SearchView openRequest={openRequest} highlightMatches={false} showCaseSensitive={false} showNavigation={false} placeholder="Search history" onSearch={onSearch}>
      <div>History entries</div>
    </SearchView>
  );
  const { rerender } = render(view(0), { wrapper: IntlTestWrapper });
  expect(screen.queryByPlaceholderText('Search history')).not.toBeInTheDocument();
  rerender(view(1));
  const input = screen.getByPlaceholderText('Search history');
  expect(input).toHaveFocus();
  expect(fireEvent.keyDown(input, { key: 'Enter', isComposing: true })).toBe(true);
  expect(fireEvent.keyDown(input, { key: 'ArrowDown' })).toBe(true);
  fireEvent.change(input, { target: { value: '山地模型' } });
  await waitFor(() => expect(onSearch).toHaveBeenLastCalledWith('山地模型', false));
  fireEvent.keyDown(document, { key: 'f', ctrlKey: true });
  expect(screen.getAllByPlaceholderText('Search history')).toHaveLength(1);
});

it('lets the input method confirm a candidate while in-conversation find is open', () => {
  render(<SearchView openRequest={1} placeholder="Find in chat" />, { wrapper: IntlTestWrapper });
  const input = screen.getByPlaceholderText('Find in chat');
  expect(fireEvent.keyDown(input, { key: 'Enter', isComposing: true })).toBe(true);
  expect(fireEvent.keyDown(input, { key: 'Enter' })).toBe(false);
});

it('routes global find only to the visible page and clears a search when leaving its scope', async () => {
  const pageSearch = vi.fn();
  const chatSearch = vi.fn();
  const view = (historyActive: boolean, chatId = 'chat-one') => (
    <>
      <SearchView active={historyActive} scopeKey="history" highlightMatches={false} placeholder="History search" onSearch={pageSearch}>
        <div>History</div>
      </SearchView>
      <SearchView active={!historyActive} scopeKey={chatId} highlightMatches={false} placeholder="Chat search" onSearch={chatSearch}>
        <div>Chat</div>
      </SearchView>
    </>
  );
  const { rerender } = render(view(true), { wrapper: IntlTestWrapper });
  fireEvent.keyDown(window, { key: 'f', metaKey: true });
  expect(screen.getByPlaceholderText('History search')).toBeInTheDocument();
  expect(screen.queryByPlaceholderText('Chat search')).not.toBeInTheDocument();
  fireEvent.change(screen.getByPlaceholderText('History search'), { target: { value: '山地' } });
  await waitFor(() => expect(pageSearch).toHaveBeenLastCalledWith('山地', false));
  expect(chatSearch).not.toHaveBeenCalled();
  rerender(view(false));
  expect(screen.queryByPlaceholderText('History search')).not.toBeInTheDocument();
  expect(screen.queryByPlaceholderText('Chat search')).not.toBeInTheDocument();
  expect(pageSearch).toHaveBeenLastCalledWith('', false);
  fireEvent.keyDown(window, { key: 'f', metaKey: true });
  expect(screen.getByPlaceholderText('Chat search')).toHaveValue('');
  rerender(view(false, 'chat-two'));
  expect(screen.queryByPlaceholderText('Chat search')).not.toBeInTheDocument();
  fireEvent.keyDown(window, { key: 'f', metaKey: true });
  expect(screen.getAllByRole('textbox')).toHaveLength(1);
  expect(screen.getByPlaceholderText('Chat search')).toHaveValue('');
});
