import { fireEvent, render, screen } from '@testing-library/react';
import { IntlProvider } from 'react-intl';
import { afterEach, expect, it, vi } from 'vitest';
import { loadMessages } from '../../i18n';
import { PrecisionCadViewport } from './PrecisionCadViewport';
import { sampling } from './sampling.fixture';

vi.mock('../Simulation/renderCapabilities', async (importOriginal) => ({
  ...(await importOriginal<typeof import('../Simulation/renderCapabilities')>()),
  createResilientWebGLRenderer: (domElement: HTMLCanvasElement) => ({
    domElement,
    setPixelRatio: vi.fn(), setSize: vi.fn(), setClearColor: vi.fn(),
    clearDepth: vi.fn(), setViewport: vi.fn(), render: vi.fn(),
    dispose: vi.fn(), forceContextLoss: vi.fn(),
  }),
  probeWebGLCapabilities: () => ({ maxTextureSize: 4096, isSoftwareRenderer: false }),
}));

afterEach(() => { vi.unstubAllGlobals(); });

it.each(['zh-CN', 'en'])('keeps preview diagnostics out of the layer menu in %s', async (locale) => {
  vi.stubGlobal('ResizeObserver', class {
    observe = vi.fn();
    disconnect = vi.fn();
  });
  const onToggleSolidParticles = vi.fn();
  const { container } = render(
    <IntlProvider locale={locale} messages={await loadMessages(locale)}>
      <PrecisionCadViewport
        documentId="plate"
        revision={1}
        selectedFaceId={null}
        onFaceSelected={vi.fn()}
        discretization={{
          unit: 'mm', axes_mm: { x: [], y: [], z: [] }, total_particles: 240, metadata_only: true,
          warnings: [{ code: 'RESOURCE_ESTIMATE_UNCERTAIN', message: 'Low confidence' }],
          cad_diagnostics: sampling.both,
        }}
        layerControls={{
          showBody: true, wireframe: false, showDomain: true, showGrid: false,
          showSolidParticles: false, showFluidParticles: false, hasDiscretization: true,
          solidCount: 240, fluidCount: 0,
          onToggleBody: vi.fn(), onToggleWireframe: vi.fn(), onToggleDomain: vi.fn(),
          onToggleGrid: vi.fn(), onToggleSolidParticles, onToggleFluidParticles: vi.fn(),
          onShowAllLayers: vi.fn(), onParticlesOnly: vi.fn(),
        }}
      />
    </IntlProvider>
  );
  fireEvent.click(screen.getByRole('button', { name: /视图与风格设置|Style & view controls/ }));
  const solid = screen.getByTestId('cad-layer-toggle-solid-particles');
  expect(screen.getByTestId('cad-layer-toggle-body').nextElementSibling).toBe(solid);
  expect(solid).toHaveTextContent('240');
  expect(container).not.toHaveTextContent(/预览计数，运行时可能变化|Preview counts may change at runtime/);
  expect(container).not.toHaveTextContent(/RESOURCE_ESTIMATE_UNCERTAIN|Low confidence|无严格内点|No strict interior/);
  fireEvent.click(solid);
  expect(onToggleSolidParticles).toHaveBeenCalledOnce();
});
