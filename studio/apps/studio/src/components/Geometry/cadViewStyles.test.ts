import * as THREE from 'three';
import { afterEach, describe, expect, it } from 'vitest';
import type { CadDocument } from '../../geometry/precisionCad';
import { applyThemeTokens } from '../../theme/theme-tokens';
import {
  CAD_GEOMETRY_STYLES,
  applyCadSchemeVertexColors,
  readCadViewportSettingsState,
  resolveCadTriangleColors,
} from './cadViewStyles';

const dualAssemblyDocument: CadDocument = {
  id: 'doc-dual',
  unit: 'mm',
  revision: 1,
  model_type: 'feature_model',
  parameters: {
    features: [
      { id: 'soil_box', kind: 'box', material: 'soil', phase: 'solid' },
      { id: 'water_sketch', kind: 'sketch' },
      { id: 'water_extrude', kind: 'extrude', source: 'water_sketch', material: 'water', phase: 'fluid' },
      { id: 'cut_boolean', kind: 'boolean', left: 'soil_box' },
      {
        id: 'scene_asm',
        kind: 'assembly',
        instances: [
          { id: 'inst_soil', source: 'cut_boolean', phase: 'solid', material: 'sand' },
          { id: 'inst_water', source: 'water_extrude', phase: 'fluid', material: 'water' },
        ],
      },
    ],
  },
};

const sampleMesh = {
  vertices: [
    [0, 0, 0],
    [1, 0, 0],
    [0, 1, 0],
    [2, 0, 0],
    [3, 0, 0],
    [2, 1, 0],
  ],
  triangles: [
    [0, 1, 2],
    [3, 4, 5],
  ],
  face_ids: ['f1', 'f2'],
  instance_ids: ['inst_soil', 'inst_water'],
};

afterEach(() => {
  applyThemeTokens('light');
});

describe('cadViewStyles color schemes and theme-following settings', () => {
  it('assigns distinct semantic colors for by_material, by_geometry, by_modeling, and uniform', () => {
    const byMaterial = resolveCadTriangleColors(sampleMesh, dualAssemblyDocument, 'by_material');
    expect(byMaterial[0]).toBe(0xd08c46);
    expect(byMaterial[1]).toBe(0x3b9ae1);
    expect(byMaterial[0]).not.toBe(byMaterial[1]);

    const byGeometry = resolveCadTriangleColors(sampleMesh, dualAssemblyDocument, 'by_geometry');
    expect(byGeometry[0]).not.toBe(byGeometry[1]);

    const byModeling = resolveCadTriangleColors(sampleMesh, dualAssemblyDocument, 'by_modeling');
    expect(byModeling[0]).not.toBe(byModeling[1]);

    const uniform = resolveCadTriangleColors(sampleMesh, dualAssemblyDocument, 'uniform');
    expect(uniform[0]).toBe(uniform[1]);
  });

  it('writes and removes vertex color attributes cleanly without touching indices', () => {
    const geom = new THREE.BufferGeometry();
    const pos = new Float32Array(sampleMesh.vertices.flat());
    geom.setAttribute('position', new THREE.BufferAttribute(pos, 3));
    geom.setIndex(sampleMesh.triangles.flat());

    expect(applyCadSchemeVertexColors(geom, sampleMesh, dualAssemblyDocument, 'by_material')).toBe(
      true
    );
    expect(geom.getAttribute('color')).toBeDefined();

    expect(applyCadSchemeVertexColors(geom, sampleMesh, dualAssemblyDocument, 'uniform')).toBe(
      false
    );
    expect(geom.getAttribute('color')).toBeUndefined();
    geom.dispose();
  });

  it('follows light/dark theme defaults and migrates legacy background settings', () => {
    applyThemeTokens('dark');
    const darkDefault = readCadViewportSettingsState(null);
    expect(darkDefault.explicitBackground).toBe(false);
    expect(darkDefault.explicitBackgroundStyle).toBe(false);
    expect(darkDefault.settings.background).toBe('#1b1d22');
    expect(darkDefault.settings.backgroundStyle).toBe('studio');
    expect(darkDefault.settings.geometryStyle).toBe('by_material');

    applyThemeTokens('light');
    const lightDefault = readCadViewportSettingsState(null);
    expect(lightDefault.settings.background).toBe('#f6f8fc');
    expect(lightDefault.settings.backgroundStyle).toBe('studio');

    const migratedPaper = readCadViewportSettingsState(
      JSON.stringify({ geometryStyle: 'sapphire_cad', backgroundStyle: 'paper' })
    );
    expect(migratedPaper.settings.geometryStyle).toBe('by_material');
    expect(migratedPaper.settings.background).toBe('#ffffff');
    expect(migratedPaper.settings.backgroundStyle).toBe('solid');
    expect(migratedPaper.explicitBackground).toBe(true);

    const migratedTheme = readCadViewportSettingsState(
      JSON.stringify({ backgroundStyle: 'theme' })
    );
    expect(migratedTheme.explicitBackground).toBe(false);
    expect(migratedTheme.explicitBackgroundStyle).toBe(false);
  });

  it('uses pure black 0x000000 default geometry feature edges across all presets', () => {
    expect(CAD_GEOMETRY_STYLES.length).toBe(4);
    for (const preset of CAD_GEOMETRY_STYLES) {
      expect(preset.edgeLightHex).toBe(0x000000);
      expect(preset.edgeDarkHex).toBe(0x000000);
    }
  });
});
