import { act, fireEvent, render, screen } from '@testing-library/react';
import { afterEach, beforeEach, expect, it, vi } from 'vitest';
import { IntlProvider } from 'react-intl';
import { IntlTestWrapper } from '../../i18n/test-utils';
import zhCompiled from '../../i18n/compiled/zh-CN.json';
import type { NativeGeometryState, ProjectResourceState } from '../../geometry/types';
import { GpuPressureNotice, ProjectResources } from './ProjectResources';

const toast = vi.hoisted(() => vi.fn());
vi.mock('../../toasts', () => ({ toastError: toast }));
const originalGeometry = window.electron.geometry;
const resources = vi.fn();
const cancelTasks = vi.fn();
const resourceHealth = vi.fn();
const healthy = {
  get observed_at() { return Date.now() / 1000; },
  memory: { total_bytes: 64 * 1024 ** 3, available_bytes: 8 * 1024 ** 3 },
  gpus: [{ index: 0, used_bytes: 2 * 1024 ** 3, available_bytes: 6 * 1024 ** 3, total_bytes: 8 * 1024 ** 3, utilization: 0 }],
  disk: { total_bytes: 500 * 1024 ** 3, available_bytes: 30 * 1024 ** 3, volume: 'F:\\' },
};
const state = {
  ok: true,
  task: { task_id: 'cad-' + 'a'.repeat(32), status: 'running' },
  document: { documents: [{ features: [], inspection_pending: true }] },
} as unknown as NativeGeometryState;
const usage: ProjectResourceState = {
  ok: true,
  observed_at: 1,
  memory: { total_bytes: 100 * 1024 ** 3, available_bytes: 2 * 1024 ** 3 },
  cad_sessions: 1,
  cad_workers: 0,
  cad_rss_bytes: null,
  cad_private_bytes: null,
};
function view(directory = '/project') {
  return (
    <IntlTestWrapper>
      <ProjectResources directory={directory} state={state} />
    </IntlTestWrapper>
  );
}
beforeEach(() => {
  vi.useFakeTimers();
  vi.stubGlobal(
    'ResizeObserver',
    class {
      observe() {}
      unobserve() {}
      disconnect() {}
    }
  );
  resources.mockReset().mockResolvedValue(usage);
  cancelTasks.mockReset().mockResolvedValue({ ok: true, requested: [], errors: [] });
  resourceHealth.mockReset().mockResolvedValue(healthy);
  toast.mockReset();
  Object.assign(window.electron, { geometry: { resources, cancelTasks, resourceHealth } });
});
afterEach(() => {
  Object.assign(window.electron, { geometry: originalGeometry });
  vi.useRealTimers();
  vi.unstubAllGlobals();
});
async function focusResources() {
  await act(async () => {
    fireEvent.focus(screen.getByRole('button', { name: 'Resources' }));
  });
}
it('shows counters on hover or focus without starting a CAD resource probe', async () => {
  render(view());
  await focusResources();
  expect(resources).not.toHaveBeenCalled();
  expect(screen.getByRole('dialog', { name: 'Resources' })).toHaveTextContent('8 GiB');
  await act(async () => {
    fireEvent.blur(screen.getByRole('button', { name: 'Resources' }));
    await vi.advanceTimersByTimeAsync(250);
  });
  expect(screen.queryByRole('dialog', { name: 'Resources' })).not.toBeInTheDocument();
});

it('requests the current task only, waits for its receipt, and exposes request failures', async () => {
  const rendered = render(view());
  await act(async () => {
    fireEvent.click(screen.getByRole('button', { name: 'Stop modeling task' }));
  });
  expect(cancelTasks).toHaveBeenCalledWith('/project', {
    mode: 'tasks',
    task_ids: [state.task!.task_id],
  });
  expect(screen.getByRole('button', { name: 'Stop modeling task' })).toBeDisabled();
  expect(screen.queryByText('Stopped')).not.toBeInTheDocument();
  rendered.rerender(view('/other'));
  cancelTasks.mockRejectedValueOnce(new Error('Cannot write cancellation record'));
  await act(async () => {
    fireEvent.click(screen.getByRole('button', { name: 'Stop modeling task' }));
  });
  expect(toast).toHaveBeenCalledWith(
    expect.objectContaining({ msg: expect.stringContaining('not confirmed') })
  );
  expect(screen.getByRole('button', { name: 'Stop modeling task' })).not.toBeDisabled();
});

it('uses cheap closed-state health checks, shows a critical badge, and never occludes the native view on hover', async () => {
  render(view());
  await act(async () => {
    await Promise.resolve();
  });
  const button = screen.getByRole('button', { name: 'Resources' });
  expect(button).toHaveAttribute('data-resource-severity', 'normal');
  expect(resources).not.toHaveBeenCalled();
  resourceHealth.mockResolvedValue({
    ...healthy,
    disk: { ...healthy.disk, available_bytes: 0.25 * 1024 ** 3 },
  });
  await act(async () => {
    await vi.advanceTimersByTimeAsync(5000);
  });
  expect(button).toHaveAttribute('data-resource-severity', 'critical');
  expect(button.querySelector('[data-resource-alert]')).not.toBeNull();
  await focusResources();
  expect(screen.getByRole('dialog', { name: 'Resources' }).closest('[data-native-geometry-overlay]')).toBeNull();
  expect(screen.getByRole('dialog', { name: 'Resources' })).toHaveTextContent('Storage available / total');
});

it('does not run any resource probes in the workspace task-stop control', async () => {
  render(
    <IntlTestWrapper>
      <ProjectResources directory="/project" state={state} showIndicator={false} />
    </IntlTestWrapper>
  );
  await act(async () => {
    await vi.advanceTimersByTimeAsync(10000);
  });
  expect(screen.queryByRole('button', { name: 'Resources' })).not.toBeInTheDocument();
  expect(resourceHealth).not.toHaveBeenCalled();
  expect(resources).not.toHaveBeenCalled();
  expect(screen.getByRole('button', { name: 'Stop modeling task' })).toBeEnabled();
});

it('keeps status beside the heading and shows genuine remaining capacity inside uniform value cells', async () => {
  resources.mockResolvedValue({
    ...usage,
    memory: { ...usage.memory, commit_bytes: 80 * 1024 ** 3, commit_limit_bytes: 100 * 1024 ** 3 },
    object_count: 9,
  });
  render(view());
  await focusResources();
  const status = screen.getByText('Resources available');
  expect(status).toHaveAttribute('data-resource-status', 'normal');
  expect(status).toHaveClass('border-b', 'text-emerald-700');
  expect(status.parentElement).toContainElement(screen.getByText('Resources'));
  const memory = screen.getByRole('meter', { name: 'Available RAM · Remaining capacity' });
  expect(memory).toHaveAttribute('aria-valuenow', '12.5');
  expect(memory.parentElement).toHaveTextContent('8 GiB / 64 GiB');
  const gpu = screen.getByRole('meter', { name: 'GPU 0 · Used capacity' });
  expect(gpu).toHaveAttribute('aria-valuenow', '25');
  expect(gpu.parentElement).toHaveTextContent('2.0 / 8.0 GiB');
  expect(screen.getByRole('dialog', { name: 'Resources' })).not.toHaveTextContent(/GPU memory used \/ total|GPU readings include all processes/);
  expect(screen.getAllByRole('meter')).toHaveLength(3);
  const cells = screen.getByRole('dialog', { name: 'Resources' }).querySelectorAll('[data-resource-value]');
  expect(cells).toHaveLength(3);
  for (const cell of cells) {
    expect(cell).toHaveClass('h-5', 'rounded-none', 'border');
    expect(cell.querySelector('[data-resource-used-stripe="true"]')).toBeInTheDocument();
    expect(cell.innerHTML).not.toMatch(/bg-(green|amber|red|blue)-400/);
  }

});


it('restores the last time range and provider when the dashboard opens again', async () => {
  localStorage.removeItem('particraft.tokenUsage.preferences');
  const original = window.electron.tokenUsage;
  const series = vi.fn(async () => [
    { provider: 'custom_deepseek', model: 'deepseek-flash', totals: [1024] },
    { provider: 'custom_deepseek', model: 'deepseek-v4-pro', totals: [2048] },
    { provider: 'chatgpt_codex', model: 'gpt-6.1-sol', totals: [4096] },
  ]);
  Object.assign(window.electron, { tokenUsage: { series } });
  try {
    const panel = render(view());
    await focusResources();
    expect(screen.getByRole('button', { name: 'Day' })).toHaveAttribute('aria-pressed', 'true');
    await act(async () => {
      fireEvent.click(screen.getByRole('button', { name: 'Hour' }));
      fireEvent.click(screen.getByRole('button', { name: 'Earlier period' }));
    });
    await act(async () => {
      fireEvent.keyDown(screen.getByRole('combobox', { name: 'Provider' }), { key: 'ArrowDown' });
    });
    await act(async () => {
      fireEvent.click(screen.getByRole('option', { name: 'DeepSeek' }));
    });
    const lastRange = series.mock.lastCall;
    panel.unmount();
    render(view());
    await focusResources();
    expect(screen.getByRole('button', { name: 'Hour' })).toHaveAttribute('aria-pressed', 'true');
    const providerSelect = screen.getByRole('combobox', { name: 'Provider' });
    expect(providerSelect).toHaveAttribute('data-value', 'custom_deepseek');
    expect(providerSelect).toHaveTextContent('DeepSeek');
    await act(async () => {
      fireEvent.keyDown(providerSelect, { key: 'ArrowDown' });
    });
    expect(screen.getByRole('option', { name: 'DeepSeek' })).toBeInTheDocument();
    expect(screen.queryByRole('option', { name: 'deepseek-v4-pro' })).not.toBeInTheDocument();
    expect(screen.getByText('3,072 tokens', { exact: true })).toBeVisible();
    expect(series.mock.lastCall).toEqual(lastRange);
  } finally {
    Object.assign(window.electron, { tokenUsage: original });
    localStorage.removeItem('particraft.tokenUsage.preferences');
  }
});

it('shows a local warning for the pressured card alone and clears it on probe failure', async () => {
  const GiB = 2 ** 30;
  resourceHealth.mockResolvedValue({
    ...healthy, gpu: null, gpus: [
      { index: 2, used_bytes: 7.5 * GiB, available_bytes: 0.25 * GiB, total_bytes: 8 * GiB, utilization: null },
      { index: 4, used_bytes: GiB, available_bytes: 15 * GiB, total_bytes: 16 * GiB, utilization: 99 },
    ],
  });
  render(<IntlTestWrapper><ProjectResources /><GpuPressureNotice /></IntlTestWrapper>);
  await focusResources();
  expect(screen.getByRole('button', { name: 'Resources' })).toHaveAttribute('data-resource-severity', 'critical');
  expect(screen.getByText(/GPU 2 low VRAM/)).toHaveTextContent('0.25 GiB free');
  expect(screen.queryByText(/GPU 4 low VRAM/)).not.toBeInTheDocument();
  expect(screen.getByText('0.25 GiB free')).toBeVisible();
  expect(screen.getByText('15.0 GiB free · 99%')).toBeVisible();
  expect(screen.queryByText(/GPU readings include all processes/)).not.toBeInTheDocument();
  expect(screen.queryByText(/24 GiB/)).not.toBeInTheDocument();
  resourceHealth.mockRejectedValue(new Error('unavailable'));
  await act(async () => { await vi.advanceTimersByTimeAsync(5000); });
  expect(screen.queryByText(/low VRAM/)).not.toBeInTheDocument();
  expect(screen.getByRole('button', { name: 'Resources' })).toHaveAttribute('data-resource-severity', 'unknown');
  expect(resourceHealth).toHaveBeenCalledTimes(3);
});

it.each([false, true])('expires low VRAM warnings without polling when indicator is absent or hidden (%s)', async hidden => {
  resourceHealth.mockResolvedValue({
    ...healthy, gpu_observed_at: Date.now() / 1000 - 9,
    gpus: [{ ...healthy.gpus[0], index: 1, available_bytes: 2 ** 30, utilization: 97 }],
  });
  render(<IntlTestWrapper>
    {hidden && <ProjectResources showIndicator={false} />}
    <GpuPressureNotice />
  </IntlTestWrapper>);
  await act(async () => { await Promise.resolve(); });
  const notice = screen.getByText('GPU 1 low VRAM · 1.0 GiB free');
  expect(notice).toBeVisible();
  await act(async () => { await vi.advanceTimersByTimeAsync(6001); });
  expect(notice).not.toBeInTheDocument();
  expect(resourceHealth).toHaveBeenCalledOnce();
});

it('shows high utilization only in GPU details and refreshes unknown readings', async () => {
  resourceHealth.mockResolvedValue({ ...healthy, gpus: [{ ...healthy.gpus[0], utilization: 96 }] });
  render(<IntlTestWrapper><ProjectResources /><GpuPressureNotice /></IntlTestWrapper>);
  await focusResources();
  expect(screen.getByText('Resources available')).toBeVisible();
  expect(screen.getByText('6.0 GiB free · 96%')).toBeVisible();
  expect(screen.queryByText(/high (GPU )?load/i)).not.toBeInTheDocument();
  resourceHealth.mockResolvedValue({ ...healthy, gpus: [{ ...healthy.gpus[0], utilization: null }] });
  await act(async () => { await vi.advanceTimersByTimeAsync(5000); });
  expect(screen.queryByText(/96%/)).not.toBeInTheDocument();
  expect(screen.getByRole('button', { name: 'Resources' })).toHaveAttribute('data-resource-severity', 'unknown');
});

it('renders concise zh-CN GPU telemetry without defensive disclaimer or redundant labels', async () => {
  const GiB = 2 ** 30;
  resourceHealth.mockResolvedValue({
    ...healthy,
    gpus: [{ index: 0, used_bytes: 3.31 * GiB, available_bytes: 28.69 * GiB, total_bytes: 32 * GiB, utilization: 15 }],
  });
  render(
    <IntlProvider locale="zh-CN" messages={zhCompiled as Record<string, string>}>
      <ProjectResources directory="/project" state={state} />
    </IntlProvider>
  );
  await act(async () => {
    fireEvent.focus(screen.getByRole('button', { name: '资源状态' }));
  });
  const dialog = screen.getByRole('dialog', { name: '资源状态' });
  expect(dialog).toHaveTextContent('GPU 0');
  expect(dialog).toHaveTextContent('3.3 / 32.0 GiB');
  expect(dialog).toHaveTextContent('可用 28.7 GiB · 15%');
  expect(dialog).not.toHaveTextContent('显存已用 / 总量');
  expect(dialog).not.toHaveTextContent('显存与负载为整卡数据');
  expect(dialog).not.toHaveTextContent('尚未确认作业使用哪张卡');
});

it('keeps hovered dashboard open while provider select portal is open above it and switches back to All providers', async () => {
  localStorage.removeItem('particraft.tokenUsage.preferences');
  const original = window.electron.tokenUsage;
  const series = vi.fn(async () => [
    { provider: 'custom_deepseek', model: 'deepseek-v4-pro', totals: [2048] },
    { provider: 'chatgpt_codex', model: 'gpt-6.1-sol', totals: [4096] },
  ]);
  Object.assign(window.electron, { tokenUsage: { series } });
  try {
    render(view());
    const trigger = screen.getByRole('button', { name: 'Resources' });
    await act(async () => {
      fireEvent.pointerEnter(trigger);
    });
    const dialog = screen.getByRole('dialog', { name: 'Resources' });
    expect(dialog).toBeInTheDocument();

    const providerSelect = screen.getByRole('combobox', { name: 'Provider' });
    await act(async () => {
      fireEvent.keyDown(providerSelect, { key: 'ArrowDown' });
    });

    const selectContent = document.querySelector('[data-slot="app-select-content"]');
    expect(selectContent).not.toBeNull();
    // Portal select z-index (260) must sit above Popover.Content z-index (200)
    const selectZ = Number(selectContent!.className.match(/z-\[(\d+)\]/)?.[1] ?? 0);
    const popoverZ = Number(dialog.className.match(/z-\[(\d+)\]/)?.[1] ?? 0);
    expect(selectZ).toBeGreaterThan(popoverZ);

    // Moving pointer off popover / blurring into portal must not close the hovered tray after 300ms+
    await act(async () => {
      fireEvent.pointerLeave(dialog);
      fireEvent.blur(providerSelect);
      await vi.advanceTimersByTimeAsync(400);
    });
    // Radix Select temporarily marks background siblings aria-hidden while open; verify the popover stays open.
    expect(screen.getByRole('dialog', { name: 'Resources', hidden: true })).toHaveAttribute(
      'data-state',
      'open'
    );

    await act(async () => {
      fireEvent.click(screen.getByRole('option', { name: 'DeepSeek' }));
    });
    expect(screen.getByRole('dialog', { name: 'Resources' })).toBeInTheDocument();
    expect(screen.getByRole('combobox', { name: 'Provider' })).toHaveAttribute('data-value', 'custom_deepseek');
    expect(screen.getByText('2,048 tokens', { exact: true })).toBeVisible();

    // Switch back to All providers (value="")
    await act(async () => {
      fireEvent.keyDown(screen.getByRole('combobox', { name: 'Provider' }), { key: 'ArrowDown' });
    });
    await act(async () => {
      fireEvent.click(screen.getByRole('option', { name: 'All providers' }));
    });
    expect(screen.getByRole('dialog', { name: 'Resources' })).toBeInTheDocument();
    expect(screen.getByRole('combobox', { name: 'Provider' })).toHaveAttribute('data-value', '');
    expect(screen.getByText('6,144 tokens', { exact: true })).toBeVisible();
  } finally {
    Object.assign(window.electron, { tokenUsage: original });
    localStorage.removeItem('particraft.tokenUsage.preferences');
  }
});

it('shows a dash when only estimated input is available', async () => {
  const original = window.electron.tokenUsage;
  const series = async () => [{ model: 'a', totals: [null], estimatedInputs: [337] }];
  Object.assign(window.electron, { tokenUsage: { series } });
  try {
    render(view());
    await focusResources();
    expect(screen.getByText('—')).toBeVisible();
    expect(screen.queryByText(/Estimated input|Usage not reported/)).toBeNull();
    expect(screen.queryByText('0 tokens')).toBeNull();
  } finally {
    Object.assign(window.electron, { tokenUsage: original });
  }
});
