import { fireEvent, render, screen, within } from '@testing-library/react';
import { describe, expect, it, vi } from 'vitest';
import { IntlTestWrapper } from '../../i18n/test-utils';
import { ViewerControls } from './ViewerControls';
import { DEFAULT_VIEW_SETTINGS } from './viewSettings';

function setup() {
  const callbacks = {
    onSettingsChange: vi.fn(),
    onFollowTheme: vi.fn(),
    onReset: vi.fn(),
    onAxisView: vi.fn(),
    onModeChange: vi.fn(),
  };
  render(
    <ViewerControls
      settings={DEFAULT_VIEW_SETTINGS}
      followingTheme
      mode="solid"
      showParticles={false}
      {...callbacks}
    />,
    { wrapper: IntlTestWrapper }
  );
  return callbacks;
}

describe('viewer controls disclosure', () => {
  it('keeps controls out of keyboard navigation until opened and closes on Escape', () => {
    setup();
    const trigger = screen.getByRole('button', { name: 'View controls' });
    expect(trigger).toHaveAttribute('aria-expanded', 'false');
    expect(screen.queryByRole('button', { name: 'Restore initial view' })).toBeNull();
    fireEvent.focus(trigger);
    const panel = screen.getByRole('group', { name: 'View controls' });
    expect(panel).not.toHaveAttribute('inert');
    expect(within(panel).getByRole('switch', { name: 'Dimension rulers' })).toHaveAttribute(
      'aria-checked',
      'true'
    );
    fireEvent.keyDown(panel, { key: 'Escape' });
    expect(trigger).toHaveAttribute('aria-expanded', 'false');
    expect(panel).toHaveAttribute('inert');
  });

  it('routes view changes without altering the other display preferences', () => {
    const callbacks = setup();
    fireEvent.mouseEnter(screen.getByRole('button', { name: 'View controls' }).parentElement!);
    fireEvent.click(screen.getByRole('button', { name: 'Z view' }));
    expect(callbacks.onAxisView).toHaveBeenCalledWith('z');
    fireEvent.click(screen.getByRole('button', { name: 'Restore initial view' }));
    expect(callbacks.onReset).toHaveBeenCalledOnce();
    fireEvent.click(screen.getByRole('switch', { name: 'Perspective' }));
    expect(callbacks.onSettingsChange).toHaveBeenCalledWith({
      ...DEFAULT_VIEW_SETTINGS,
      perspective: false,
      dimensions: true,
      background: '#f6f8fc',
    });
    fireEvent.click(screen.getByRole('button', { name: 'Wireframe' }));
    expect(callbacks.onModeChange).toHaveBeenCalledWith('wireframe');
    const followBtn = screen.getByRole('button', { name: 'Follow theme' });
    expect(followBtn).toHaveAttribute('aria-pressed', 'true');
    fireEvent.click(followBtn);
    expect(callbacks.onFollowTheme).toHaveBeenCalledOnce();
    expect(screen.queryByRole('button', { name: 'Blueprint' })).toBeNull();
    expect(screen.queryByRole('button', { name: 'Blueprint navy background' })).toBeNull();
  });
});
