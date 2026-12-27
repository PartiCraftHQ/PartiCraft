import { act, cleanup, fireEvent, render, screen, within } from '@testing-library/react';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { IntlTestWrapper } from '../../i18n/test-utils';
import type { CadAppliedDataset, CadDocument } from '../../geometry/precisionCad';
import { PrecisionCadModelTree } from './PrecisionCadModelTree';
import type { PrecisionCadLayers } from './PrecisionCadPreprocessing';
import { sampling } from './sampling.fixture';

afterEach(() => {
  cleanup();
  vi.useRealTimers();
});

const richDocument: CadDocument = {
  id: 'doc-12345678',
  revision: 3,
  unit: 'mm',
  model_type: 'feature_model',
  parameters: {
    features: [
      { id: 'f_box', kind: 'box', label: 'Slope block', width_mm: 40, depth_mm: 20, height_mm: 10, phase: 'solid' },
      { id: 'f_cyl', kind: 'cylinder', label: 'Nozzle pipe', radius_mm: 5, height_mm: 25, phase: 'fluid' },
      { id: 'f_sph', kind: 'sphere', radius_mm: 8 },
      { id: 'f_cone', kind: 'cone', radius1_mm: 6, radius2_mm: 2, height_mm: 12 },
      { id: 'f_cut', kind: 'boolean', operation: 'cut', left: 'f_box', right: 'f_cyl' },
      { id: 'f_sketch', kind: 'sketch', profile: 'circle', plane: 'xy' },
      { id: 'f_ext', kind: 'extrude', profile: 'f_sketch', distance_mm: 15 },
      {
        id: 'f_asm',
        kind: 'assembly',
        instances: [
          { id: 'inst_solid', source: 'f_box', phase: 'solid' },
          { id: 'inst_water', source: 'f_cyl', phase: 'fluid' },
        ],
      },
    ],
  },
};

const dualDatasets: CadAppliedDataset[] = [
  {
    kind: 'discretization',
    document_id: 'doc-12345678',
    revision: 3,
    manifest_path: 'models/discretization-dual/manifest.json',
    cell_count: 1200,
    particle_count: 640,
    solid_particle_count: 240,
    fluid_particle_count: 400,
  },
  {
    kind: 'mesh',
    document_id: 'doc-12345678',
    revision: 3,
    mesh_path: 'models/mesh-dual.msh',
    node_count: 512,
    element_count: 1800,
  },
];

const dualLayers: PrecisionCadLayers = {
  documentId: 'doc-12345678',
  revision: 3,
  showDomain: true,
  showGrid: true,
  showParticles: true,
  showSolidParticles: true,
  showFluidParticles: true,
  preview: {
    unit: 'mm',
    axes_mm: { x: [0, 20, 40], y: [0, 10, 20], z: [0, 5, 10] },
    particles_mm: [[1, 1, 1], [15, 5, 5]],
    total_particles: 640,
    particle_stride: 1,
    phases: {
      solid: { particles_mm: [[1, 1, 1]], total_particles: 240, particle_stride: 1 },
      fluid: { particles_mm: [[15, 5, 5]], total_particles: 400, particle_stride: 1 },
    },
  },
};

describe('PrecisionCadModelTree', () => {
  it('renders clean Model tree trigger without document hashes, auto-expands on hover, and stays open when pinned', () => {
    vi.useFakeTimers();
    const { container } = render(
      <PrecisionCadModelTree
        documents={[richDocument]}
        document={richDocument}
        volumeMm3={8000}
        working={false}
        datasets={dualDatasets}
        selectedDatasetPath="models/discretization-dual/manifest.json"
        layers={{
          ...dualLayers,
          preview: {
            ...dualLayers.preview,
            warnings: [{ code: 'RESOURCE_ESTIMATE_UNCERTAIN', message: 'Low confidence' }],
            cad_diagnostics: sampling.both,
          },
        }}
        showBody={true}
        onSelectDocument={vi.fn()}
        onToggleBody={vi.fn()}
        onToggleGrid={vi.fn()}
        onToggleSolidParticles={vi.fn()}
        onToggleFluidParticles={vi.fn()}
        onIsolatePhase={vi.fn()}
        onShowAllLayers={vi.fn()}
        onParticlesOnly={vi.fn()}
      />,
      { wrapper: IntlTestWrapper }
    );

    const root = container.firstElementChild as HTMLElement;
    const trigger = screen.getByRole('combobox', { name: 'Model tree' });
    expect(trigger).toHaveClass('h-7', 'text-xs');
    expect(trigger.textContent).toBe('Model tree');
    expect(trigger.textContent).not.toContain('doc-1234');

    const dropdown = screen.getByTestId('cad-model-tree-dropdown');
    expect(dropdown.getAttribute('aria-hidden')).toBe('true');
    const expectNoNotice = () => {
      expect(root).not.toHaveTextContent(/预览计数，运行时可能变化|Preview counts may change at runtime/);
      expect(root).not.toHaveTextContent(/RESOURCE_ESTIMATE_UNCERTAIN|Low confidence|无严格内点|No strict interior/);
    };
    expectNoNotice();

    fireEvent.mouseEnter(root);
    expect(dropdown.getAttribute('aria-hidden')).toBe('false');
    expect(trigger.getAttribute('aria-expanded')).toBe('true');
    expectNoNotice();

    fireEvent.mouseLeave(root);
    act(() => {
      vi.advanceTimersByTime(250);
    });
    expect(dropdown.getAttribute('aria-hidden')).toBe('true');

    // Pinning via click keeps dropdown open even after mouse leaves.
    fireEvent.click(trigger);
    expect(dropdown.getAttribute('aria-hidden')).toBe('false');
    fireEvent.mouseLeave(root);
    act(() => {
      vi.advanceTimersByTime(300);
    });
    expect(dropdown.getAttribute('aria-hidden')).toBe('false');
  });

  it('renders geometry & particle nodes without boundary faces or origin row, with per-phase and per-entity eye + cite controls', () => {
    const onToggleSolid = vi.fn();
    const onToggleFluid = vi.fn();
    const onIsolatePhase = vi.fn();
    const onToggleEntityVisibility = vi.fn();
    const onCiteEntity = vi.fn();

    const docV2: CadDocument = {
      ...richDocument,
      id: 'doc-87654321',
      revision: 1,
    };

    const { container } = render(
      <PrecisionCadModelTree
        documents={[richDocument, docV2]}
        document={richDocument}
        rigidFeatureBodies={new Map([['f_cone', ['instance:one', 'instance:two']]])}
        volumeMm3={8000}
        working={false}
        datasets={dualDatasets}
        selectedDatasetPath="models/discretization-dual/manifest.json"
        layers={dualLayers}
        showBody={true}
        hiddenBodyIds={new Set()}
        onSelectDocument={vi.fn()}
        onToggleBody={vi.fn()}
        onToggleEntityVisibility={onToggleEntityVisibility}
        onCiteEntity={onCiteEntity}
        onToggleGrid={vi.fn()}
        onToggleSolidParticles={onToggleSolid}
        onToggleFluidParticles={onToggleFluid}
        onIsolatePhase={onIsolatePhase}
        onShowAllLayers={vi.fn()}
        onParticlesOnly={vi.fn()}
      />,
      { wrapper: IntlTestWrapper }
    );

    fireEvent.click(screen.getByRole('combobox', { name: 'Model tree' }));

    const rigid = within(screen.getByTestId('cad-tree-rigid-group'));
    expect(rigid.getByText('Rigid')).toBeTruthy();
    fireEvent.click(rigid.getByTestId('cad-tree-entity-visibility-f_cone'));
    expect(onToggleEntityVisibility).toHaveBeenCalledWith(['instance:one', 'instance:two']);
    onToggleEntityVisibility.mockClear();

    // Boundary faces section and Origin row are completely removed
    expect(screen.queryByText('Boundary faces')).toBeNull();
    expect(screen.queryByRole('button', { name: 'Faces' })).toBeNull();
    expect(screen.queryByText(/Origin \(0, 0, 0 mm\)/)).toBeNull();

    // Sequential version badges V1 / V2
    expect(screen.getByText('V1')).toBeTruthy();
    expect(screen.getByText('V2')).toBeTruthy();

    const iconKinds = new Set(
      Array.from(container.querySelectorAll('svg[data-icon-kind]')).map((el) =>
        el.getAttribute('data-icon-kind')
      )
    );
    expect(iconKinds).toContain('solid_group');
    expect(iconKinds).toContain('fluid_group');
    expect(iconKinds).toContain('wedge');
    expect(iconKinds).toContain('cylinder');
    expect(iconKinds).toContain('sphere');
    expect(iconKinds).toContain('cone');
    expect(iconKinds).toContain('boolean_cut');
    expect(iconKinds).toContain('sketch_circle');
    expect(iconKinds).toContain('extrude');
    expect(iconKinds).toContain('assembly');
    expect(iconKinds).toContain('instance');
    expect(iconKinds).toContain('solid_particles');
    expect(iconKinds).toContain('fluid_particles');
    expect(iconKinds).toContain('grid');
    expect(iconKinds).toContain('mesh');

    // Level-2 Solid / Fluid geometry sub-branches with visibility toggles
    const solidGroup = screen.getByTestId('cad-tree-solid-group');
    const fluidGroup = screen.getByTestId('cad-tree-fluid-group');
    expect(solidGroup.textContent).toContain('Solid');
    expect(solidGroup.textContent).toContain('6');
    expect(solidGroup.textContent).toContain('Slope block');
    expect(fluidGroup.textContent).toContain('Fluid');
    expect(fluidGroup.textContent).toContain('1');
    expect(fluidGroup.textContent).toContain('Nozzle pipe');
    expect(within(fluidGroup).getByText('Nozzle pipe')).toBeTruthy();

    fireEvent.click(screen.getByTestId('cad-tree-toggle-solid-visibility'));
    fireEvent.click(screen.getByTestId('cad-tree-toggle-fluid-visibility'));
    expect(onToggleEntityVisibility).toHaveBeenCalledTimes(2);

    // Per-entity Eye & Cite buttons
    const hideButtons = screen.getAllByRole('button', { name: /^Hide entity:/ });
    expect(hideButtons.length).toBeGreaterThanOrEqual(8);
    fireEvent.click(hideButtons[0]);
    expect(onToggleEntityVisibility).toHaveBeenCalledTimes(3);

    const citeButtons = screen.getAllByRole('button', { name: /^Cite to chat:/ });
    expect(citeButtons.length).toBeGreaterThanOrEqual(8);
    fireEvent.click(citeButtons[0]);
    expect(onCiteEntity).toHaveBeenCalledTimes(1);

    const fluidToggle = fluidGroup.querySelector('button') as HTMLButtonElement;
    fireEvent.click(fluidToggle);
    expect(within(fluidGroup).queryByText('Nozzle pipe')).toBeNull();
    fireEvent.click(fluidToggle);
    expect(within(fluidGroup).getByText('Nozzle pipe')).toBeTruthy();

    fireEvent.click(screen.getByRole('button', { name: 'Solid particles' }));
    expect(onToggleSolid).toHaveBeenCalledTimes(1);

    fireEvent.click(screen.getByRole('button', { name: 'Fluid particles' }));
    expect(onToggleFluid).toHaveBeenCalledTimes(1);

    fireEvent.click(screen.getByRole('button', { name: 'Isolate solid' }));
    expect(onIsolatePhase).toHaveBeenCalledWith('solid');

    fireEvent.click(screen.getByRole('button', { name: 'Isolate fluid' }));
    expect(onIsolatePhase).toHaveBeenCalledWith('fluid');

    const searchInput = screen.getByPlaceholderText('Filter features, particles, mesh…');
    fireEvent.change(searchInput, { target: { value: 'Nozzle' } });
    expect(within(screen.getByTestId('cad-tree-fluid-group')).getByText('Nozzle pipe')).toBeTruthy();
    expect(screen.queryByText('Sphere')).toBeNull();
    expect(screen.queryByTestId('cad-tree-solid-group')).toBeNull();
    expect(screen.getByTestId('cad-tree-fluid-group')).toBeTruthy();
  });
});
