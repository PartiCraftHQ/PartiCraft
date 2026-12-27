import { fireEvent, render, screen } from '@testing-library/react';
import { afterEach, beforeEach, expect, it, vi } from 'vitest';
import { IntlTestWrapper } from '../i18n/test-utils';
import LauncherView from './LauncherView';

const original = window.electron;
const closeWindow = vi.fn();
const createChatWindow = vi.fn();

beforeEach(() => {
  vi.useFakeTimers();
  vi.clearAllMocks();
  Object.assign(window, { electron: { ...original, closeWindow, createChatWindow } });
});
afterEach(() => {
  Object.assign(window, { electron: original });
  vi.useRealTimers();
});

it('keeps the launcher open and the draft intact on Escape, then submits normally', () => {
  render(<LauncherView />, { wrapper: IntlTestWrapper });
  const input = screen.getByRole('textbox');
  fireEvent.change(input, { target: { value: '创建圆柱' } });
  fireEvent.keyDown(input, { key: 'Escape' });
  vi.advanceTimersByTime(300);
  expect(closeWindow).not.toHaveBeenCalled();
  expect(input).toHaveValue('创建圆柱');
  fireEvent.submit(input.closest('form')!);
  expect(createChatWindow).toHaveBeenCalledWith(expect.objectContaining({ query: '创建圆柱' }));
  vi.advanceTimersByTime(200);
  expect(closeWindow).toHaveBeenCalledOnce();
});
