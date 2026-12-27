import { describe, expect, it, vi } from 'vitest';
import { fireEvent, render, screen } from '@testing-library/react';
import * as THREE from 'three';
import { DEFAULT_VIEW_SETTINGS, normalizeViewSettings, themeDefaultDisplay } from './viewSettings';
import { cloudFromPoints, ParticleCloudLayer } from './ParticleCloudLayer';
import { RenderingControls } from './RenderingControls';
import { IntlTestWrapper } from '../../i18n/test-utils';

describe('rendering preferences', () => {
  it('provides distinct neutral display defaults for light and dark themes', () => {
    expect(themeDefaultDisplay(false)).toEqual({
      background: '#f6f8fc',
      backgroundStyle: 'studio',
    });
    expect(themeDefaultDisplay(true)).toEqual({
      background: '#1b1d22',
      backgroundStyle: 'studio',
    });
  });

  it('migrates legacy settings and rejects invalid persisted values', () => {
    expect(normalizeViewSettings({ perspective: false, background: '#172033' })).toEqual({
      ...DEFAULT_VIEW_SETTINGS,
      perspective: false,
      background: '#172033',
    });
    expect(
      normalizeViewSettings({
        particleScale: NaN,
        lighting: 'false',
        appearance: 'unknown',
        particleShape: 'triangle',
        background: 'invalid',
      })
    ).toEqual(DEFAULT_VIEW_SETTINGS);
    expect(normalizeViewSettings({ particleScale: 50 }).particleScale).toBe(4);
    expect(normalizeViewSettings({ particleScale: -1 }).particleScale).toBe(0.25);
  });
  it('changes presentation only, retaining all positions, fields and the fixed initial radius', () => {
    const cloud = cloudFromPoints([
      { particle_id: 1, position: [0, 0, 0], pressure: 100 },
      { particle_id: 2, position: [2, 0, 0], pressure: 200 },
    ]);
    const layer = new ParticleCloudLayer(cloud, 0.2);
    const material = layer.mesh.material as THREE.ShaderMaterial;
    const disposed = vi.fn();
    layer.mesh.customDepthMaterial!.addEventListener('dispose', disposed);
    layer.setField('pressure', [100, 200]);
    for (const shape of ['sphere', 'disc', 'cube', 'square', 'diamond', 'ring'] as const) {
      layer.setDisplaySettings({
        ...DEFAULT_VIEW_SETTINGS,
        particleShape: shape,
        particleScale: 2,
        shadows: true,
        particleOutline: true,
      });
      expect(layer.mesh.geometry.drawRange.count).toBe(2);
      expect(layer.mesh.geometry.getAttribute('position').array).toBe(cloud.positions);
      expect(Array.from(layer.mesh.geometry.getAttribute('value').array)).toEqual([100, 200]);
      expect(layer.displayRadius).toBe(0.4);
      expect(layer.radius).toBe(0.2);
      expect(layer.mesh.castShadow).toBe(true);
    }
    expect(
      normalizeViewSettings({
        particleShape: 'cube',
        particleOutline: true,
        backgroundStyle: 'studio',
      })
    ).toEqual({
      ...DEFAULT_VIEW_SETTINGS,
      particleShape: 'cube',
      particleOutline: true,
      backgroundStyle: 'studio',
    });
    expect(normalizeViewSettings({ backgroundStyle: 'blueprint' }).backgroundStyle).toBe(
      'studio'
    );
    expect(normalizeViewSettings({ backgroundStyle: 'unknown' }).backgroundStyle).toBe('studio');
    layer.setSurfaceOnly(true);
    expect(material.colorWrite).toBe(false);
    layer.setSurfaceOnly(false);
    expect(material.colorWrite).toBe(true);
    layer.setDisplaySettings({ ...DEFAULT_VIEW_SETTINGS, lighting: false, shadows: true });
    expect(layer.mesh.castShadow).toBe(false);
    layer.mesh.geometry.dispose();
    material.dispose();
    expect(disposed).toHaveBeenCalledOnce();
  });
  it('hides unavailable water controls by default and reveals advanced rendering controls on demand', () => {
    const onChange = vi.fn();
    const { rerender } = render(
      <RenderingControls
        settings={DEFAULT_VIEW_SETTINGS}
        onChange={onChange}
        hasParticles
        waterAvailable={false}
      />,
      { wrapper: IntlTestWrapper }
    );
    expect(screen.queryByRole('combobox', { name: 'Particle appearance' })).toBeNull();
    expect(screen.queryByRole('option', { name: 'Water surface' })).toBeNull();
    expect(screen.queryByText(/unavailable on this graphics device/i)).toBeNull();
    expect(screen.queryByRole('combobox', { name: 'Particle shape' })).toBeNull();
    fireEvent.change(screen.getByRole('slider', { name: 'Particle size' }), {
      target: { value: '1.5' },
    });
    expect(onChange).toHaveBeenLastCalledWith({ ...DEFAULT_VIEW_SETTINGS, particleScale: 1.5 });

    fireEvent.click(screen.getByRole('button', { name: 'Advanced rendering' }));
    expect(screen.getByRole('combobox', { name: 'Particle shape' })).not.toBeDisabled();
    fireEvent.click(screen.getByRole('button', { name: 'Cube' }));
    expect(onChange).toHaveBeenLastCalledWith({ ...DEFAULT_VIEW_SETTINGS, particleShape: 'cube' });
    fireEvent.click(screen.getByRole('switch', { name: 'Particle outline' }));
    expect(onChange).toHaveBeenLastCalledWith({
      ...DEFAULT_VIEW_SETTINGS,
      particleOutline: true,
    });

    if (!Element.prototype.scrollIntoView) {
      Element.prototype.scrollIntoView = () => {};
    }
    rerender(
      <RenderingControls
        settings={{ ...DEFAULT_VIEW_SETTINGS, appearance: 'water' }}
        onChange={onChange}
        hasParticles
        waterAvailable
      />
    );
    expect(screen.getByRole('combobox', { name: 'Particle shape' })).toBeDisabled();
    const appearanceTrigger = screen.getByRole('combobox', { name: 'Particle appearance' });
    expect(appearanceTrigger).toHaveTextContent('Water surface');
    fireEvent.keyDown(appearanceTrigger, { key: 'ArrowDown' });
    expect(screen.getByRole('option', { name: 'Water surface' })).not.toBeDisabled();
    fireEvent.keyDown(screen.getByRole('option', { name: 'Water surface' }), { key: 'Escape' });
    fireEvent.click(screen.getByRole('switch', { name: 'Ground shadows' }));
    expect(onChange).toHaveBeenLastCalledWith({
      ...DEFAULT_VIEW_SETTINGS,
      appearance: 'water',
      shadows: true,
    });
  });
});
