import fs from 'node:fs';
import os from 'node:os';
import path from 'node:path';
import { render, screen, waitFor } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { IntlTestWrapper } from '../i18n/test-utils';
import {
  computeSafeCapturePixelRatio,
  readScreenshotScale,
  subscribeScreenshotScale,
  writeScreenshotScale,
} from '../utils/screenshotSettings';
import { registerCanvasRender, renderCanvasNow } from '../components/Simulation/renderCapabilities';
import ProviderConfigurationModal from '../components/settings/providers/modal/ProviderConfigurationModal';
import type { ProviderDetails } from '../types/providers';
import { ProjectDialog } from '../projects/ProjectDialog';
import { ProjectRepository } from '../projects/projectRepository';
import { JobContinuationStore } from '../acp/jobContinuationStore';
import type { JobContinuation } from '../jobs/types';

vi.mock('../components/ModelAndProviderContext', () => ({
  useModelAndProvider: () => ({
    getCurrentModelAndProvider: vi.fn().mockResolvedValue({
      provider: 'chatgpt_codex',
      model: 'gpt-5.4',
    }),
  }),
}));

vi.mock('../acp/providers', () => ({
  acpAuthenticateProvider: vi.fn(),
  acpDeleteCustomProvider: vi.fn(),
  acpDeleteProviderConfig: vi.fn(),
  acpEnableProvider: vi.fn(),
  acpRefreshProviderDetails: vi.fn(),
  acpSaveProviderConfig: vi.fn(),
  acpReadProviderConfig: vi.fn().mockResolvedValue([]),
}));

describe('v1.8.4 regression suite (11.23-11.28 xlsx fixes)', () => {
  afterEach(() => {
    vi.unstubAllGlobals();
  });
  beforeEach(() => {
    localStorage.clear();
  });

  it('defaults screenshot clarity to 2x, notifies subscribers, clamps GPU dimensions, and restores after capture', () => {
    expect(readScreenshotScale()).toBe(2);
    const seen: number[] = [];
    const unsubscribe = subscribeScreenshotScale((scale) => seen.push(scale));
    expect(writeScreenshotScale(4)).toBe(4);
    expect(readScreenshotScale()).toBe(4);
    expect(seen).toEqual([4]);
    unsubscribe();

    // Ensure maxDimension ceiling prevents oversized WebGL renderbuffers
    expect(computeSafeCapturePixelRatio(2000, 1500, 4, 4096)).toBeCloseTo(4096 / 2000, 4);

    const canvas = document.createElement('canvas');
    canvas.width = 800;
    canvas.height = 600;
    vi.spyOn(canvas, 'toDataURL').mockReturnValue('data:image/png;base64,AAAA');
    const calls: string[] = [];
    const unregister = registerCanvasRender(canvas, (scale) => {
      calls.push(`render:${scale ?? 'normal'}`);
      if (!scale) return undefined;
      canvas.width = 800 * scale;
      canvas.height = 600 * scale;
      return () => {
        calls.push('restore');
        canvas.width = 800;
        canvas.height = 600;
      };
    });

    writeScreenshotScale(3);
    const captured = (
      canvas as HTMLCanvasElement & { __particraftCapturePng?: () => string | null }
    ).__particraftCapturePng?.();
    expect(captured).toBe('data:image/png;base64,AAAA');
    expect(calls).toEqual(['render:3', 'restore']);
    expect(canvas.width).toBe(800);

    const restoreManual = renderCanvasNow(canvas, 2);
    expect(canvas.width).toBe(1600);
    restoreManual?.();
    expect(canvas.width).toBe(800);
    unregister();
  });

  it('renders ChatGPT Codex as OAuth without showing AcpReadinessPanel even when uses_acp=true and config_keys=[]', () => {
    const codexProvider: ProviderDetails = {
      name: 'chatgpt_codex',
      is_configured: false,
      is_available: true,
      visible_in_setup: true,
      deprecated: false,
      provider_type: 'Builtin',
      uses_acp: true,
      metadata: {
        name: 'chatgpt_codex',
        display_name: 'ChatGPT Subscription',
        description: 'Use your ChatGPT Plus/Pro subscription',
        default_model: 'gpt-5.4',
        known_models: [],
        model_doc_link: '',
        config_keys: [],
      },
    };

    render(
      <ProviderConfigurationModal
        provider={codexProvider}
        onClose={vi.fn()}
        onConfigured={vi.fn()}
      />,
      { wrapper: IntlTestWrapper }
    );

    expect(screen.queryByText(/ACP/i)).not.toBeInTheDocument();
    expect(
      screen.getByRole('button', { name: /Continue with ChatGPT|Sign in|登录/i })
    ).toBeInTheDocument();
  });

  it.each([true, false])('keeps the chosen parent directory for archive = %s', async (portable) => {
    vi.stubGlobal('ResizeObserver', class {
      observe() {}
      unobserve() {}
      disconnect() {}
    });
    const user = userEvent.setup();
    const openMock = vi.fn().mockResolvedValue({
      id: 'proj-d-drive',
      name: 'DamBreak',
      rootPath: 'D:\\SimProjects\\DamBreak',
      conversationsDir: 'D:\\SimProjects\\DamBreak\\conversations',
      createdAt: '2026-11-28T00:00:00Z',
      updatedAt: '2026-11-28T00:00:00Z',
    });
    const listMock = vi.fn().mockResolvedValue([]);
    const createArchiveMock = vi.fn().mockResolvedValue({ id: 'mounted-project' });

    Object.assign(window, {
      appConfig: { get: (key: string) => (key === 'PARTICRAFT_WORKING_DIR' ? 'D:\\SimProjects' : undefined) },
      electron: {
        ...window.electron,
        projects: {
          ...window.electron?.projects,
          open: openMock,
          list: listMock,
          createArchive: createArchiveMock,
        },
      },
    });

    const onCreated = vi.fn();
    const onClose = vi.fn();
    render(<ProjectDialog onClose={onClose} onCreated={onCreated} />, {
      wrapper: IntlTestWrapper,
    });

    const inputs = screen.getAllByRole('textbox');
    await user.type(inputs[0], 'DamBreak');
    await user.clear(inputs[1]);
    await user.type(inputs[1], 'D:\\SimProjects');
    expect(screen.getByRole('dialog')).not.toHaveAttribute('aria-describedby');
    const archive = screen.getByRole('checkbox', { name: 'Single-file project package (.pac)' });
    expect(archive).toBeChecked();
    const preview = 'D:\\SimProjects\\DamBreak';
    expect(screen.getByText(preview + '.pac')).toHaveClass('font-mono');
    const hint = screen.getByRole('button', { name: /Bundle geometry/ });
    expect(hint.closest('label')).toBeNull();
    await user.hover(hint);
    expect(await screen.findByRole('tooltip')).toHaveTextContent('another device');
    await user.click(hint);
    expect(archive).toBeChecked();
    expect(createArchiveMock).not.toHaveBeenCalled();
    await user.click(archive);
    expect(screen.getByText(preview)).toHaveClass('font-mono');
    if (portable) await user.click(archive);
    await user.click(screen.getByRole('button', { name: /New project|新建项目/i }));

    await waitFor(() => expect(onCreated).toHaveBeenCalledTimes(1));
    if (portable) {
      expect(createArchiveMock).toHaveBeenCalledWith('DamBreak', preview + '.pac');
      expect(openMock).not.toHaveBeenCalled();
    } else {
      expect(openMock).toHaveBeenCalledWith(preview, 'DamBreak');
      expect(createArchiveMock).not.toHaveBeenCalled();
    }
    expect(localStorage.getItem('particraft.projects.defaultParentDir')).toBe('D:\\SimProjects');
  });

  describe('JobContinuationStore without .mpm-studio/workflow.json', () => {
    let tempRoot = '';
    afterEach(() => {
      if (tempRoot) fs.rmSync(tempRoot, { recursive: true, force: true });
    });

    it('transitions cleanly without ENOENT and persists notified state to prevent duplicate toasts', () => {
      tempRoot = fs.mkdtempSync(path.join(os.tmpdir(), 'particraft-v184-cont-'));
      const repository = new ProjectRepository(path.join(tempRoot, 'registry.json'));
      const project = repository.open(path.join(tempRoot, 'project'), 'PrecisionCadProj');
      const workspace = repository.prepare(project.rootPath);
      repository.bind(workspace.path, 'session-cad');

      // Intentionally do NOT create .mpm-studio/workflow.json (Precision CAD mode)
      const cont: JobContinuation = {
        id: 'cont-cad-1',
        backend: 'mpm',
        job_id: 'job-cad001',
        projectId: project.id,
        sessionId: 'session-cad',
        directory: workspace.path,
        validation_id: 'val-1',
        intentRevision: 0,
        instructions: '结果后处理',
        constraints: { mode: 'automatic' },
        state: 'waiting',
        created_at: '2026-11-28T01:00:00Z',
      };
      fs.mkdirSync(path.join(workspace.path, '.particraft', 'continuations'), { recursive: true });
      fs.writeFileSync(
        path.join(workspace.path, '.particraft', 'continuations', 'job-cad001.json'),
        JSON.stringify(cont)
      );

      const store = new JobContinuationStore(() => repository);
      const terminalEvent = {
        id: 'ev-1',
        status: 'failed',
        validation_id: 'val-1',
        observed_at: '2026-11-28T01:05:00Z',
      };
      expect(store.transition(cont, cont.id, 'running', terminalEvent).claimed).toBe(true);
      expect(store.transition(cont, cont.id, 'failed').claimed).toBe(true);
      const notified = store.transition(cont, cont.id, 'notified');
      expect(notified.claimed).toBe(true);
      expect(notified.continuation.state).toBe('failed');
      expect(notified.continuation.notified_at).toBeTruthy();

      // Reloading store after app restart preserves failed state AND notified_at so toast never loops
      const reloaded = new JobContinuationStore(() => repository).list()[0];
      expect(reloaded.state).toBe('failed');
      expect(reloaded.notified_at).toBeTruthy();
    });
  });
});
