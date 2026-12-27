import { Float32BufferAttribute, Mesh } from 'three';
import { act, cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react';
import { IntlProvider } from 'react-intl';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import type { CadDisplay, CadReply, CadRequest, CadViewRequest, CadViewTarget } from '../../geometry/precisionCad';
import { hydrateBinaryViews } from '../../geometry/frameViews';
import { CadDocumentStore } from './cadDocumentStore';
import { PrecisionCadPanel } from './PrecisionCadPanel';
import { CadScene, PrecisionCadViewport } from './PrecisionCadViewport';

vi.mock('../Simulation/renderCapabilities', async (importOriginal) => {
  const actual = await importOriginal<typeof import('../Simulation/renderCapabilities')>();
  return {
    ...actual,
    createResilientWebGLRenderer: vi.fn((canvas: HTMLCanvasElement) => ({
      domElement: canvas,
      localClippingEnabled: false,
      autoClear: true,
      capabilities: { isWebGL2: true, maxTextureSize: 4096 },
      extensions: { has: () => true },
      getContext: () => ({
        getParameter: () => 4096,
        getExtension: () => null,
      }),
      setPixelRatio: vi.fn(),
      setSize: vi.fn(),
      setClearColor: vi.fn(),
      clearDepth: vi.fn(),
      setViewport: vi.fn(),
      render: vi.fn(),
      dispose: vi.fn(),
      forceContextLoss: vi.fn(),
    })),
    probeWebGLCapabilities: vi.fn(() => ({
      isWebGL2: true,
      supportsFloatColorBuffer: true,
      supportsHalfFloatColorBuffer: true,
      supportsFragDepth: true,
      supportsWater: true,
      fluidDepthType: 1015,
      isSoftwareRenderer: false,
      maxTextureSize: 4096,
    })),
  };
});

class MockResizeObserver {
  observe = vi.fn();
  unobserve = vi.fn();
  disconnect = vi.fn();
}

const originalElectron = window.electron;
const originalResizeObserver = globalThis.ResizeObserver;

beforeEach(() => {
  globalThis.ResizeObserver = MockResizeObserver as unknown as typeof ResizeObserver;
});

afterEach(() => {
  cleanup();
  window.electron = originalElectron;
  globalThis.ResizeObserver = originalResizeObserver;
  vi.clearAllMocks();
});

function sampleDisplay(revision = 1): CadDisplay {
  return {
    document: {
      id: 'doc-hull-1',
      name: 'Cargo Ship',
      unit: 'mm',
      model_type: 'rectangular_through_hole_plate',
      revision,
      parameters: { width_mm: 40, depth_mm: 30, thickness_mm: 10, hole_radius_mm: 3 },
    },
    measurements: { volume_mm3: 11700 },
    mesh: {
      vertices: [
        [0, 0, 0],
        [40, 0, 0],
        [0, 30, 0],
      ],
      triangles: [[0, 1, 2]],
      face_ids: ['top'],
    },
  };
}

describe('PrecisionCadViewport documentStore statusText regression (HUB-098)', () => {
  it('clears status overlay and shows top-left tree and top-right actions when mesh comes from documentStore', () => {
    const store = new CadDocumentStore();
    const display = sampleDisplay(1);
    const meta = store.publish(display)!;

    render(
      <IntlProvider locale="zh-CN" defaultLocale="en" messages={{}}>
        <PrecisionCadViewport
          documentStore={store}
          meshGeneration={meta.generation}
          document={display.document}
          documentId={display.document.id}
          revision={display.document.revision}
          documentVolumeMm3={meta.measurements.volume_mm3}
          selectedFaceId={null}
          onFaceSelected={vi.fn()}
          loadingMessage="正在生成三维几何模型，实时同步渲染中…"
          topLeftOverlay={<div data-testid="mock-top-left-tree">Model Tree</div>}
        />
      </IntlProvider>
    );

    expect(screen.queryByText('正在生成三维几何模型，实时同步渲染中…')).toBeNull();
    expect(screen.queryByText('暂无几何模型')).toBeNull();
    expect(screen.queryByRole('status')).toBeNull();
    expect(screen.getByTestId('mock-top-left-tree')).toBeVisible();
    expect(screen.getByTestId('viewport-topright-actions')).toBeVisible();
    expect(screen.getByLabelText('3D model viewport')).toHaveAttribute('tabindex', '0');
  });

  it('shows loadingMessage and hides overlays when documentStore and discretization buffers are all empty', () => {
    const store = new CadDocumentStore();

    render(
      <IntlProvider locale="zh-CN" defaultLocale="en" messages={{}}>
        <PrecisionCadViewport
          documentStore={store}
          meshGeneration={0}
          document={null}
          documentId={null}
          revision={null}
          selectedFaceId={null}
          onFaceSelected={vi.fn()}
          loadingMessage="正在生成三维几何模型，实时同步渲染中…"
          topLeftOverlay={<div data-testid="mock-top-left-tree">Model Tree</div>}
        />
      </IntlProvider>
    );

    expect(screen.getByRole('status')).toHaveTextContent('正在生成三维几何模型，实时同步渲染中…');
    expect(screen.queryByTestId('mock-top-left-tree')).toBeNull();
    expect(screen.queryByTestId('viewport-topright-actions')).toBeNull();
  });

  it('treats non-empty binary solid particle buffers as scene content even without a CAD mesh', () => {
    const store = new CadDocumentStore();

    render(
      <IntlProvider locale="zh-CN" defaultLocale="en" messages={{}}>
        <PrecisionCadViewport
          documentStore={store}
          meshGeneration={0}
          document={null}
          documentId={null}
          revision={null}
          selectedFaceId={null}
          onFaceSelected={vi.fn()}
          solidPositionsM={new Float32Array([0, 0, 0, 0.1, 0.2, 0.3])}
          loadingMessage="正在生成三维几何模型，实时同步渲染中…"
          topLeftOverlay={<div data-testid="mock-top-left-tree">Preview Notice</div>}
        />
      </IntlProvider>
    );

    expect(screen.queryByRole('status')).toBeNull();
    expect(screen.getByTestId('mock-top-left-tree')).toBeVisible();
    expect(screen.getByTestId('viewport-topright-actions')).toBeVisible();
  });

  it('PrecisionCadPanel with modelingActive=true clears generating overlay and shows model tree and viewport actions once document loads into documentStore', async () => {
    const display = sampleDisplay(1);
    const request = vi.fn(
      async (_directory: string, _sessionId: string, call: CadRequest): Promise<CadReply> => {
        if (call.action === 'workspace_state') {
          return {
            ok: true,
            result: {
              documents: [display.document],
              selection: null,
            },
          };
        }
        return { ok: true, result: display };
      }
    );
    window.electron = {
      precisionCad: { request },
      projects: { revealFile: vi.fn(async () => undefined) },
    } as unknown as typeof originalElectron;

    render(
      <IntlProvider locale="zh-CN" defaultLocale="en" messages={{}}>
        <PrecisionCadPanel directory="/project" sessionId="live-cad" modelingActive />
      </IntlProvider>
    );

    await waitFor(() => {
      expect(screen.getByTestId('viewport-topright-actions')).toBeVisible();
    });

    expect(screen.queryByText('正在生成三维几何模型，实时同步渲染中…')).toBeNull();
    expect(screen.queryByText('暂无几何模型')).toBeNull();
    expect(screen.getByRole('combobox', { name: 'Model tree' })).toBeVisible();
  });
});

it('applies solid, wireframe and a centered section once, preserving manual changes on focus and remount', async () => {
  let command: CadViewRequest = { nonce: 'stale', created_at_ms: Date.now() - 60000, render_mode: 'section' };
  const request = vi.fn(async (_dir: string, _session: string, call: CadRequest): Promise<CadReply> => {
    if (call.action === 'workspace_state') {
      return { ok: true, result: { documents: [sampleDisplay(3).document], selection: null, view_request: command } };
    }
    if (call.action !== 'get_document') throw new Error(call.action);
    return { ok: true, result: sampleDisplay(call.revision) };
  });
  window.electron = { precisionCad: { request } } as unknown as typeof originalElectron;
  const panel = (target?: CadViewTarget) => (
    <IntlProvider locale="en">
      <PrecisionCadPanel directory="/project" sessionId="cad-mode" cadViewRequest={target} />
    </IntlProvider>
  );
  const mounted = render(panel());
  const controls = await screen.findByRole('button', { name: 'Style & view controls' });
  fireEvent.click(controls);
  const wire = screen.getByTestId('cad-layer-toggle-wireframe');
  const section = screen.getByTestId('cad-section-toggle');
  const canvas = screen.getByLabelText('3D model viewport');
  expect(section).toHaveAttribute('aria-checked', 'false');
  const focus = async () => act(async () => { window.dispatchEvent(new Event('focus')); });
  command = { nonce: 'wire', created_at_ms: Date.now(), render_mode: 'wireframe', document_id: 'doc-hull-1', revision: 1 };
  await focus();
  await waitFor(() => expect(wire).toHaveAttribute('aria-checked', 'true'));
  fireEvent.click(wire);
  await focus();
  expect(wire).toHaveAttribute('aria-checked', 'false');
  expect(request.mock.calls.filter(([, , call]) => call.action === 'get_document').map(([, , call]) =>
    'revision' in call ? call.revision : 0
  )).toEqual([3, 1]);
  mounted.rerender(panel({ mode: 'section', documentId: 'doc-hull-1', revision: 1 }));
  await waitFor(() => expect(section).toHaveAttribute('aria-checked', 'true'));
  expect(canvas).toHaveAttribute('data-section-enabled', 'true');
  expect(canvas).toHaveAttribute('data-section-position', '0.5');
  fireEvent.click(section);
  await focus();
  expect(section).toHaveAttribute('aria-checked', 'false');
  mounted.rerender(panel({ mode: 'wireframe' }));
  await waitFor(() => expect(wire).toHaveAttribute('aria-checked', 'true'));
  mounted.rerender(panel({ mode: 'solid' }));
  await waitFor(() => expect(wire).toHaveAttribute('aria-checked', 'false'));
  expect(section).toHaveAttribute('aria-checked', 'false');
  expect(request.mock.calls.filter(([, , call]) => call.action === 'get_document')).toHaveLength(2);
  mounted.unmount();
  render(panel());
  fireEvent.click(await screen.findByRole('button', { name: 'Style & view controls' }));
  expect(screen.getByTestId('cad-layer-toggle-wireframe')).toHaveAttribute('aria-checked', 'false');
});

it.each([0, 12])('preserves surface depth during motion with %i edge vertices', (count) => {
  const canvas = document.createElement('canvas');
  const scene = new CadScene(canvas, vi.fn(), vi.fn());
  try {
    scene.replace(sampleDisplay().mesh, { documentId: 'doc-hull-1', revision: 1 });
    scene['edges']!.geometry.setAttribute('position', new Float32BufferAttribute(new Float32Array(count * 3), 3));
    scene['applyInteractiveSimplification'](true);
    expect(scene['body']!.visible).toBe(true);
    expect(scene['bodyMaterial'].wireframe).toBe(false);
    expect(scene['bodyMaterial'].depthWrite).toBe(true);
    scene['applyInteractiveSimplification'](false);
    expect(scene['body']!.visible).toBe(true);
  } finally {
    scene.dispose();
  }
});

it('orients only a closed inward instance without mutating the cache or reordering faces', () => {
  const scene = new CadScene(document.createElement('canvas'), vi.fn(), vi.fn());
  const triangles = [[0, 1, 2], [0, 3, 1], [0, 2, 3], [3, 2, 1]];
  const mesh = {
    vertices: [[0,0,0], [1,0,0], [0,1,0], [0,0,1]],
    triangles: [...triangles, [3, 2, 1]],
    face_ids: ['a','b','c','d','e'],
    instance_ids: ['closed','closed','closed','closed','open'],
  };
  try {
    const before = mesh.triangles.flat();
    scene.replace(mesh, { documentId: 'assembly', revision: 1 });
    expect(Array.from(scene['data']!.indices)).toEqual([0,2,1, 0,1,3, 0,3,2, 3,1,2, 3,2,1]);
    expect(mesh.triangles.flat()).toEqual(before);
    const oriented = scene['data']!.indices.slice();
    scene.replace(null, undefined);
    scene.replace(mesh, { documentId: 'assembly', revision: 1 });
    expect(scene['data']!.indices).toEqual(oriented);
    expect(mesh.triangles.flat()).toEqual(before);
  } finally {
    scene.dispose();
  }
});

it.each(['blur', 'pointercancel'])('resets motion on %s and preserves manual wireframe', (event) => {
  const canvas = document.createElement('canvas');
  Object.defineProperty(canvas, 'clientHeight', { value: 800 });
  const scene = new CadScene(canvas, vi.fn(), vi.fn());
  try {
    scene.replace(sampleDisplay().mesh, { documentId: 'plate', revision: 1 });
    scene['preprocessingWireframe'] = true;
    scene['updateBodyAppearance']();
    scene['startInteraction']();
    const camera = scene['camera'];
    const distance = camera.position.distanceTo(scene['controls'].target);
    camera.position.x += distance / 5000;
    expect(scene['hasCameraMovedSinceStart']()).toBe(false);
    camera.position.x += distance / 100;
    expect(scene['hasCameraMovedSinceStart']()).toBe(true);
    scene['applyInteractiveSimplification'](true);
    (event === 'blur' ? window : canvas).dispatchEvent(new Event(event));
    expect(scene['interacting']).toBe(false);
    scene['applyInteractiveSimplification'](false);
    expect(scene['bodyMaterial'].wireframe).toBe(true);
  } finally {
    scene.dispose();
  }
});

it.each([undefined, 0, 3100000.03125])('aligns local preview layers with absolute axes at %s m', (y) => {
  const scene = new CadScene(document.createElement('canvas'), vi.fn(), vi.fn());
  const offset: [number, number, number] = y ? [520000, y, 120] : [0, 0, 0];
  const [x, axisY, z] = offset.map((v) => [v * 1000, v * 1000 + 100]);
  const points = new Float32Array([0, 0.01, 0, 0, 0.02, 0]);
  const options = {
    preview: {
      unit: 'mm' as const,
      grid_kind: 'octree' as const,
      origin_offset_m: y === undefined ? undefined : offset,
      axes_mm: { x: x!, y: axisY!, z: z! },
      total_particles: 4,
    },
    solidPositionsM: points,
    fluidPositionsM: points,
    gridLeafBoxesM: new Float32Array([0, 0.01, 0, 0.01, 0.01, 0.01]),
    binaryRigids: [{
      id: 'triangle',
      vertices_m: new Float32Array([...points, 0.01, 0.01, 0]),
      triangles: new Uint32Array([0, 1, 2]),
    }],
    showBody: true,
    wireframe: false,
    showDomain: true,
    showGrid: true,
    showParticles: true,
    showSolidParticles: true,
    showFluidParticles: true,
  };
  try {
    scene.showPreprocessing(options);
    scene.showPreprocessing(options);
    expect(scene['origin'][1]).toBe(offset[1] * 1000 + 50);
    for (const layer of [scene['solidParticles'], scene['fluidParticles']]) {
      const attr = layer!.geometry.getAttribute('position');
      expect(attr.getY(0)).toBeCloseTo(-40);
      expect(attr.getY(1)).toBeCloseTo(-30);
    }
    const rigid = scene['previewRigids']!.getObjectByName('triangle');
    if (!(rigid instanceof Mesh)) throw new Error('Missing preview rigid');
    expect(Array.from(rigid.geometry.getAttribute('position').array)).toEqual([
      -50, -40, -50, -50, -30, -50, -40, -40, -50,
    ]);
    const grid = scene['grid']!;
    expect(grid.userData.octreeOrigin).toEqual([50, 50, 50]);
    expect(grid.geometry.boundingBox!.min.y).toBeCloseTo(-40);
    expect(grid.geometry.boundingBox!.max.y).toBeCloseTo(-30);
  } finally {
    scene.dispose();
  }
});

it('keeps the double-precision MPB1 offset separate from local particle data', () => {
  const points = new Float32Array([0, 0.01, 0, 0, 0.02, 0]);
  const reply = hydrateBinaryViews({
    ok: true,
    binary: points.buffer,
    result: {
      discretization_layer: {
        layer: 'particles',
        origin_offset_m: [520000, 3100000.03125, 120],
        positions_binary_view: {
          dtype: '<f4', offset: 0, length: 6, nbytes: 24, shape: [2, 3], unit: 'm',
        },
      },
    },
  });
  if (!reply.ok || !('discretization_layer' in reply.result)) throw new Error('Missing layer');
  const layer = reply.result.discretization_layer;
  expect(layer.origin_offset_m).toEqual([520000, 3100000.03125, 120]);
  expect(layer.positions_m).toEqual(points);
  expect(layer.positions_m!.buffer).toBe(points.buffer);
});

it('preserves the MPB1 origin offset and local rigid vertices during hydration', () => {
  const binary = new ArrayBuffer(48);
  const vertices = new Float32Array(binary, 0, 9);
  vertices.set([0, 0.01, 0, 0, 0.02, 0, 0.01, 0.01, 0]);
  new Uint32Array(binary, 36).set([0, 1, 2]);
  const reply = hydrateBinaryViews({
    ok: true,
    binary,
    result: {
      discretization_layer: {
        layer: 'rigids',
        origin_offset_m: [520000, 3100000.03125, 120],
        rigids_binary_views: [{
          id: 'triangle',
          vertices_m: { dtype: '<f4', offset: 0, length: 9, nbytes: 36, shape: [3, 3], unit: 'm' },
          triangles: { dtype: '<u4', offset: 36, length: 3, nbytes: 12, shape: [1, 3] },
        }],
      },
    },
  });
  if (!reply.ok || !('discretization_layer' in reply.result)) throw new Error('Missing layer');
  const layer = reply.result.discretization_layer;
  expect(layer.origin_offset_m).toEqual([520000, 3100000.03125, 120]);
  expect(layer.rigids?.[0]?.vertices_m).toEqual(vertices);
  expect(layer.rigids?.[0]?.vertices_m?.buffer).toBe(binary);
});
