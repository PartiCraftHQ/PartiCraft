import { fireEvent, render, screen } from '@testing-library/react';
import { describe, expect, it, vi } from 'vitest';
import { IntlTestWrapper } from '../../i18n/test-utils';
import { FieldLegend } from './FieldLegend';
import { ParticlePreview } from './ParticlePreview';
import { viewportPalette } from './viewportTheme';
import { cloudFromPoints } from './ParticleCloudLayer';

vi.mock('./SimulationScene', () => ({
  SimulationScene: class {
    supportsWater = true;
    update = vi.fn();
    setHighlightedFaces = vi.fn();
    cameraState = vi.fn(() => null);
    setDisplaySettings = vi.fn();
    dispose = vi.fn();
  },
}));

describe('result overlay contrast', () => {
  it.each([10, null])('shows frame time without a sampling badge (total %s)', (totalCount) => {
    const cloud = {
      ...cloudFromPoints([{ particle_id: 1, position: [0, 0, 0] }]),
      totalCount,
      sampled: true,
    };
    render(<ParticlePreview frame={{ points: [], cloud }} time={0.25} />, {
      wrapper: IntlTestWrapper,
    });
    expect(screen.getByText('Time: 0.25 s')).toBeVisible();
    expect(screen.queryByText(/Preview 1/)).not.toBeInTheDocument();
  });

  it('uses the real custom canvas luminance rather than the application theme', () => {
    expect(viewportPalette('#000000').text).toBe('#ffffff');
    expect(viewportPalette('#0d0d0f').text).toBe('#ffffff');
    expect(viewportPalette('#ffffff').text).toBe('#111111');
    expect(viewportPalette('#00ff00').text).toBe('#111111');
  });

  it('changes legend text and ticks together without changing field colors or values', () => {
    const props = {
      frame: { points: [], ranges: { pressure: [0, 100] as [number, number] } },
      field: 'pressure',
      label: 'Pressure',
      unit: 'Pa',
    };
    const { rerender } = render(<FieldLegend {...props} background="#ffffff" />, {
      wrapper: IntlTestWrapper,
    });
    const legend = screen.getByRole('figure');
    const gradient = legend.querySelector('[style*="gradient"]') as HTMLElement;
    const originalScale = gradient.style.background;
    expect(legend.style.getPropertyValue('--viewport-text')).toBe('#111111');
    expect(legend.style.getPropertyValue('--viewport-contrast-target')).toBe('black');
    expect(legend.style.getPropertyValue('--viewport-ui-border')).toContain('--appearance-contrast-border-boost');
    rerender(<FieldLegend {...props} background="#000000" />);
    expect(legend.style.getPropertyValue('--viewport-text')).toBe('#ffffff');
    expect(legend.style.getPropertyValue('--viewport-contrast-target')).toBe('white');
    expect(legend.style.getPropertyValue('--viewport-ui-text')).toContain('--appearance-contrast-base');
    expect(gradient.style.background).toBe(originalScale);
    expect(legend.textContent).toContain('100');
    expect(legend.querySelectorAll('.bg-current')).toHaveLength(3);
  });

  it('notifies sibling overlays when the user changes the background and themes native popups', () => {
    localStorage.clear();
    const onBackgroundChange = vi.fn();
    const { container } = render(
      <ParticlePreview frame={null} time={0.25} onBackgroundChange={onBackgroundChange} />,
      { wrapper: IntlTestWrapper }
    );
    fireEvent.click(screen.getByRole('button', { name: 'View controls' }));
    fireEvent.click(screen.getByRole('button', { name: 'Dark background' }));
    expect(onBackgroundChange).toHaveBeenLastCalledWith('#0d0d0f');
    const viewport = container.querySelector('.particle-viewport') as HTMLElement;
    expect(viewport.style.getPropertyValue('--viewport-text')).toBe('#ffffff');
    expect(viewport.style.colorScheme).toBe('dark');
    expect(screen.getByText('Time: 0.25 s')).toHaveClass('viewport-text');
    fireEvent.change(screen.getByLabelText('Custom background color'), {
      target: { value: '#fefefe' },
    });
    expect(onBackgroundChange).toHaveBeenLastCalledWith('#fefefe');
    expect(viewport.style.getPropertyValue('--viewport-text')).toBe('#111111');
    expect(viewport.style.colorScheme).toBe('light');
    localStorage.clear();
  });
});
