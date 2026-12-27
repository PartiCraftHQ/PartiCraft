import { cleanup, fireEvent, render, screen } from '@testing-library/react';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { AppSelect } from './AppSelect';

// Polyfill PointerEvent / scrollIntoView helpers required by Radix Select in jsdom
if (!Element.prototype.hasPointerCapture) {
  Element.prototype.hasPointerCapture = () => false;
}
if (!Element.prototype.setPointerCapture) {
  Element.prototype.setPointerCapture = () => {};
}
if (!Element.prototype.releasePointerCapture) {
  Element.prototype.releasePointerCapture = () => {};
}
if (!Element.prototype.scrollIntoView) {
  Element.prototype.scrollIntoView = () => {};
}

afterEach(() => {
  cleanup();
});

describe('AppSelect', () => {
  const options = [
    { value: '', label: 'All projects' },
    { value: 'proj-a', label: 'Project Alpha' },
    { value: 'proj-b', label: 'Project Beta' },
  ];

  it('handles empty-string option value cleanly and round-trips "" to onValueChange', () => {
    const onValueChange = vi.fn();
    render(
      <AppSelect
        aria-label="Project filter"
        value="proj-a"
        onValueChange={onValueChange}
        options={options}
      />
    );

    const trigger = screen.getByRole('combobox', { name: 'Project filter' });
    expect(trigger.textContent).toContain('Project Alpha');
    expect(trigger.className).toContain('focus-visible:ring-ring-primary');
    expect(trigger.className).not.toContain('ring-border-strong');

    fireEvent.keyDown(trigger, { key: 'ArrowDown' });
    const allOption = screen.getByRole('option', { name: 'All projects' });
    fireEvent.click(allOption);

    expect(onValueChange).toHaveBeenCalledWith('');
  });

  it('renders empty-string current value without Radix crash and selects non-empty option', () => {
    const onValueChange = vi.fn();
    render(
      <AppSelect
        aria-label="Project filter"
        value=""
        onValueChange={onValueChange}
        options={options}
        size="sm"
        tone="viewport"
      />
    );

    const trigger = screen.getByRole('combobox', { name: 'Project filter' });
    expect(trigger.textContent).toContain('All projects');

    fireEvent.keyDown(trigger, { key: 'Enter' });
    const betaOption = screen.getByRole('option', { name: 'Project Beta' });
    fireEvent.click(betaOption);

    expect(onValueChange).toHaveBeenCalledWith('proj-b');
  });

  it('fires onOpenChange when opened and closed (supports ViewerControls hover-panel lock)', () => {
    const onOpenChange = vi.fn();
    render(
      <AppSelect
        aria-label="Color map"
        value="proj-a"
        onValueChange={vi.fn()}
        onOpenChange={onOpenChange}
        options={options}
        size="xs"
        tone="viewport"
      />
    );

    const trigger = screen.getByRole('combobox', { name: 'Color map' });
    fireEvent.keyDown(trigger, { key: 'ArrowDown' });
    expect(onOpenChange).toHaveBeenCalledWith(true);

    const opt = screen.getByRole('option', { name: 'Project Beta' });
    fireEvent.click(opt);
    expect(onOpenChange).toHaveBeenCalledWith(false);
  });

  it('uses valid viewport variables with global fallbacks on Trigger and opaque global theme tokens on portaled Content', () => {
    render(
      <div className="particle-viewport">
        <AppSelect
          aria-label="Viewport field"
          value="proj-a"
          onValueChange={vi.fn()}
          groups={[{ label: 'Field group', options }]}
          size="sm"
          tone="viewport"
        />
      </div>
    );

    const trigger = screen.getByRole('combobox', { name: 'Viewport field' });
    fireEvent.keyDown(trigger, { key: 'ArrowDown' });

    const content = document.body.querySelector('[data-slot="app-select-content"]');
    expect(content).not.toBeNull();
    // Portal mounts outside .particle-viewport onto document.body
    expect(trigger.closest('.particle-viewport')?.contains(content)).toBe(false);

    // Must never reference non-existent CSS variables
    for (const invalidVar of ['--viewport-field', '--viewport-panel', '--viewport-text-muted']) {
      expect(trigger.outerHTML).not.toContain(invalidVar);
      expect(content!.outerHTML).not.toContain(invalidVar);
    }

    // Trigger uses defined --viewport-* tokens with global --color-* fallbacks
    expect(trigger.className).toContain('var(--viewport-background,var(--color-background-primary))');
    expect(trigger.className).toContain('var(--viewport-text,var(--color-text-primary))');
    expect(trigger.className).toContain('var(--viewport-border,var(--color-border-primary))');
    const chevron = trigger.querySelector('svg');
    expect(chevron?.getAttribute('class') ?? '').toContain(
      'var(--viewport-muted,var(--color-text-secondary))'
    );

    // Portaled menu uses opaque global theme tokens matching ViewportCapturePopover
    expect(content!.className).toContain('bg-background-primary');
    expect(content!.className).toContain('border-border-primary');
    expect(content!.className).toContain('text-text-primary');
    expect(content!.className).toContain('shadow-lg');
    expect(content!.className).not.toContain('--viewport-');

    const groupLabel = screen.getByText('Field group');
    expect(groupLabel.className).toContain('text-text-secondary');

    const option = screen.getByRole('option', { name: 'Project Beta' });
    expect(option.className).toContain('focus:bg-background-secondary');
    expect(option.className).toContain('data-[highlighted]:bg-background-secondary');
  });
});
