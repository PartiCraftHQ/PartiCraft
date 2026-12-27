import * as THREE from 'three';
import type { BackgroundStyle } from './viewSettings';

function parseHexRgb(hex: string): [number, number, number] {
  const clean = /^#[0-9a-f]{6}$/i.test(hex) ? hex : '#0d0d0f';
  return [
    Number.parseInt(clean.slice(1, 3), 16),
    Number.parseInt(clean.slice(3, 5), 16),
    Number.parseInt(clean.slice(5, 7), 16),
  ];
}

export function isDarkColor(hex: string): boolean {
  const [r, g, b] = parseHexRgb(hex);
  return (0.2126 * r + 0.7152 * g + 0.0722 * b) / 255 < 0.45;
}

function clampByte(v: number): number {
  return Math.max(0, Math.min(255, Math.round(v)));
}

function mixRgb(
  a: [number, number, number],
  b: [number, number, number],
  t: number
): string {
  const r = clampByte(a[0] + (b[0] - a[0]) * t);
  const g = clampByte(a[1] + (b[1] - a[1]) * t);
  const bl = clampByte(a[2] + (b[2] - a[2]) * t);
  return `rgb(${r}, ${g}, ${bl})`;
}

/**
 * Create a CanvasTexture for styled WebGL scene backgrounds so screenshots and
 * video exports capture gradients and studio lighting cleanly.
 */
export function createBackgroundTexture(
  baseHex: string,
  style: BackgroundStyle
): THREE.CanvasTexture | null {
  if (style === 'solid' || style === 'grid') return null;
  if (typeof document === 'undefined') return null;

  const canvas = document.createElement('canvas');
  canvas.width = 512;
  canvas.height = 512;
  const ctx = canvas.getContext('2d');
  if (!ctx) return null;

  const base = parseHexRgb(baseHex);
  const dark = isDarkColor(baseHex);

  if (style === 'gradient') {
    const grad = ctx.createLinearGradient(0, 0, 0, canvas.height);
    if (dark) {
      grad.addColorStop(0, mixRgb(base, [8, 8, 10], 0.55));
      grad.addColorStop(0.55, mixRgb(base, [20, 20, 24], 0.4));
      grad.addColorStop(1, mixRgb(base, [32, 32, 37], 0.45));
    } else {
      grad.addColorStop(0, mixRgb(base, [226, 229, 234], 0.55));
      grad.addColorStop(0.58, mixRgb(base, [244, 245, 247], 0.72));
      grad.addColorStop(1, mixRgb(base, [255, 255, 255], 0.88));
    }
    ctx.fillStyle = grad;
    ctx.fillRect(0, 0, canvas.width, canvas.height);
  } else if (style === 'studio') {
    // Primary sculpted studio spotlight pool: bright stage center fading smoothly to vignette corners.
    const stageGrad = ctx.createRadialGradient(
      canvas.width * 0.5,
      canvas.height * 0.44,
      canvas.width * 0.03,
      canvas.width * 0.5,
      canvas.height * 0.48,
      canvas.width * 0.76
    );
    if (dark) {
      stageGrad.addColorStop(0, mixRgb(base, [96, 108, 128], 0.46));
      stageGrad.addColorStop(0.28, mixRgb(base, [56, 63, 76], 0.52));
      stageGrad.addColorStop(0.62, mixRgb(base, [22, 25, 31], 0.65));
      stageGrad.addColorStop(1, mixRgb(base, [7, 8, 11], 0.84));
    } else {
      stageGrad.addColorStop(0, mixRgb(base, [255, 255, 255], 0.92));
      stageGrad.addColorStop(0.32, mixRgb(base, [246, 248, 252], 0.65));
      stageGrad.addColorStop(0.68, mixRgb(base, [222, 226, 234], 0.58));
      stageGrad.addColorStop(1, mixRgb(base, [196, 203, 215], 0.66));
    }
    ctx.fillStyle = stageGrad;
    ctx.fillRect(0, 0, canvas.width, canvas.height);

    // Secondary overhead spotlight cone halo for crisp industrial-design stage depth.
    const overheadGrad = ctx.createRadialGradient(
      canvas.width * 0.5,
      canvas.height * 0.24,
      canvas.width * 0.01,
      canvas.width * 0.5,
      canvas.height * 0.34,
      canvas.width * 0.52
    );
    if (dark) {
      overheadGrad.addColorStop(0, 'rgba(218, 230, 248, 0.14)');
      overheadGrad.addColorStop(0.45, 'rgba(180, 198, 224, 0.055)');
      overheadGrad.addColorStop(1, 'rgba(0, 0, 0, 0)');
    } else {
      overheadGrad.addColorStop(0, 'rgba(255, 255, 255, 0.55)');
      overheadGrad.addColorStop(0.5, 'rgba(255, 255, 255, 0.18)');
      overheadGrad.addColorStop(1, 'rgba(255, 255, 255, 0)');
    }
    ctx.fillStyle = overheadGrad;
    ctx.fillRect(0, 0, canvas.width, canvas.height);
  }

  const texture = new THREE.CanvasTexture(canvas);
  texture.colorSpace = THREE.SRGBColorSpace;
  texture.minFilter = THREE.LinearFilter;
  texture.magFilter = THREE.LinearFilter;
  texture.needsUpdate = true;
  return texture;
}

export function createFloorGrid(divisions = 24): THREE.GridHelper {
  const grid = new THREE.GridHelper(1, divisions, 0x52525b, 0x3f3f46);
  // Three.js GridHelper lies on XZ plane by default; PartiCraft scenes are Z-up.
  grid.rotation.x = Math.PI / 2;
  const mats = Array.isArray(grid.material) ? grid.material : [grid.material];
  mats.forEach((mat) => {
    mat.transparent = true;
    mat.opacity = 0.34;
    mat.depthWrite = false;
  });
  grid.visible = false;
  return grid;
}

export function updateFloorGridAppearance(grid: THREE.GridHelper, baseHex: string) {
  const dark = isDarkColor(baseHex);
  const mats = Array.isArray(grid.material) ? grid.material : [grid.material];
  const colorHex = dark ? 0x71717a : 0x94a3b8;
  mats.forEach((mat) => {
    if ('color' in mat && mat.color instanceof THREE.Color) {
      mat.color.setHex(colorHex);
    }
    mat.opacity = dark ? 0.42 : 0.46;
  });
}
