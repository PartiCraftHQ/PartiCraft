import { act, cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { IntlTestWrapper } from '../i18n/test-utils';
import { MAX_DROPPED_FILE_SIZE_BYTES } from '../hooks/useFileDrop';
import { ChatState } from '../types/chatState';
import ChatInput from './ChatInput';

const alerts = vi.hoisted(() => ({ addAlert: vi.fn(), clearAlerts: vi.fn() }));
const attachments = vi.hoisted(() => ({
  path: vi.fn(),
  compress: vi.fn(),
  storeDraft: vi.fn(),
}));
const toastErrorMock = vi.hoisted(() => vi.fn());

vi.mock('../toasts', () => ({ toastError: toastErrorMock }));
vi.mock('../utils/fileAttachment', () => ({ getAttachmentPath: attachments.path }));
vi.mock('../utils/conversionUtils', async (importOriginal) => ({
  ...(await importOriginal<typeof import('../utils/conversionUtils')>()),
  compressImageDataUrl: attachments.compress,
}));
vi.mock('../utils/draftImages', async (importOriginal) => ({
  ...(await importOriginal<typeof import('../utils/draftImages')>()),
  encodeDraftImages: (items: unknown) => items,
  storeDraftImage: attachments.storeDraft,
}));
vi.mock('./alerts', () => ({
  AlertType: { Error: 'error', Warning: 'warning', Info: 'info' },
  useAlerts: () => alerts,
}));
vi.mock('./ModelAndProviderContext', () => ({
  useModelAndProvider: () => ({
    currentModel: 'configured-model',
    currentProvider: 'configured-provider',
    getCurrentModelAndProvider: async () => ({}),
  }),
}));
vi.mock('../workflow/useWorkflow', () => ({
  useWorkflow: () => ({ state: null }),
}));
vi.mock('../workflow/WorkflowControls', () => ({
  AutomationSelector: () => null,
  WorkflowDecisionCard: () => null,
  ReferenceChips: () => null,
}));
vi.mock('./settings/models/bottom_bar/ModelsBottomBar', () => ({ default: () => null }));
vi.mock('./bottom_menu/DirSwitcher', () => ({ DirSwitcher: () => null }));
vi.mock('./bottom_menu/BottomMenuExtensionSelection', () => ({
  BottomMenuExtensionSelection: () => null,
}));
vi.mock('./MentionPopover', () => ({ default: () => null }));
vi.mock('../hooks/useAudioRecorder', () => ({
  useAudioRecorder: () => ({ isEnabled: false, isRecording: false, isTranscribing: false }),
}));
vi.mock('../acp/providers', () => ({ acpGetProviderDetails: vi.fn() }));
vi.mock('../utils/canonical', () => ({ fetchCanonicalModelInfo: vi.fn() }));

function makeSizedFile(name: string, type: string, sizeBytes: number): File {
  const file = new File(['x'], name, { type });
  Object.defineProperty(file, 'size', { value: sizeBytes });
  return file;
}

describe('HUB-136 Task 5: ChatInput cross-channel 10-image cap & 50 MB upfront guard', () => {
  beforeEach(() => {
    toastErrorMock.mockReset();
    attachments.compress.mockReset().mockImplementation(async (raw: string) => raw);
    attachments.path.mockReset().mockImplementation(async (file: File) => `/workspace/${file.name}`);
    attachments.storeDraft
      .mockReset()
      .mockImplementation(async (_dataUrl: string, name: string) => `/drafts/${name}`);
    window.localStorage.clear();
    window.sessionStorage.clear();
    vi.stubGlobal(
      'ResizeObserver',
      class {
        observe() {}
        disconnect() {}
      }
    );
  });

  afterEach(() => {
    cleanup();
    vi.unstubAllGlobals();
  });

  it('enforces a unified 10-image limit across paste + drag-drop + paperclip channels', async () => {
    const handleSubmit = vi.fn();
    const { container } = render(
      <ChatInput
        sessionId="sess-hub136-cap"
        workingDir="/workspace"
        handleSubmit={handleSubmit}
        chatState={ChatState.Idle}
        hasActiveRun={false}
        setView={vi.fn()}
      />,
      { wrapper: IntlTestWrapper }
    );

    const textarea = screen.getByTestId('chat-input');
    const dropZone = container.querySelector('[data-drop-zone="true"]')!;
    const fileInput = container.querySelector('input[type="file"]') as HTMLInputElement;

    // 1. Paste 4 images (total = 4)
    const pastedBatch = Array.from({ length: 4 }, (_, idx) =>
      makeSizedFile(`paste-${idx + 1}.png`, 'image/png', 1024)
    );
    await act(async () => {
      fireEvent.paste(textarea, {
        clipboardData: {
          files: pastedBatch,
          getData: () => '',
        },
      });
    });
    await waitFor(() => expect(attachments.compress).toHaveBeenCalledTimes(4));

    // 2. Drag-drop 4 images (total = 8)
    const droppedBatch = Array.from({ length: 4 }, (_, idx) =>
      makeSizedFile(`drop-${idx + 1}.png`, 'image/png', 1024)
    );
    await act(async () => {
      fireEvent.drop(dropZone, {
        dataTransfer: { files: droppedBatch },
      });
    });
    await waitFor(() => expect(attachments.compress).toHaveBeenCalledTimes(8));

    // 3. Attach 2 images via paperclip (total = 10 -> allowed!)
    const pickerAllowed = [
      makeSizedFile('pick-1.png', 'image/png', 1024),
      makeSizedFile('pick-2.png', 'image/png', 1024),
    ];
    await act(async () => {
      fireEvent.change(fileInput, { target: { files: pickerAllowed } });
    });
    await waitFor(() => expect(attachments.compress).toHaveBeenCalledTimes(10));
    expect(toastErrorMock).not.toHaveBeenCalled();

    // 4. Attempting an 11th image via paperclip is blocked upfront (zero extra compress call)
    await act(async () => {
      fireEvent.change(fileInput, {
        target: { files: [makeSizedFile('overflow-pick.png', 'image/png', 1024)] },
      });
    });
    expect(attachments.compress).toHaveBeenCalledTimes(10);
    expect(toastErrorMock).toHaveBeenCalledTimes(1);
    expect(toastErrorMock.mock.calls[0]![0].msg).toMatch(/10/);

    // 5. Attempting an 11th image via drag-drop is also blocked upfront
    await act(async () => {
      fireEvent.drop(dropZone, {
        dataTransfer: { files: [makeSizedFile('overflow-drop.png', 'image/png', 1024)] },
      });
    });
    expect(attachments.compress).toHaveBeenCalledTimes(10);

    // 6. Attempting an 11th image via paste is also blocked upfront
    await act(async () => {
      fireEvent.paste(textarea, {
        clipboardData: {
          files: [makeSizedFile('overflow-paste.png', 'image/png', 1024)],
          getData: () => '',
        },
      });
    });
    expect(attachments.compress).toHaveBeenCalledTimes(10);
  });

  it('intercepts >50 MB files in paperclip handleFileInputChange upfront while still attaching valid files', async () => {
    const { container } = render(
      <ChatInput
        sessionId="sess-hub136-size"
        workingDir="/workspace"
        handleSubmit={vi.fn()}
        chatState={ChatState.Idle}
        hasActiveRun={false}
        setView={vi.fn()}
      />,
      { wrapper: IntlTestWrapper }
    );

    const fileInput = container.querySelector('input[type="file"]') as HTMLInputElement;
    const hugeStep = makeSizedFile(
      'huge_terrain.step',
      'application/step',
      MAX_DROPPED_FILE_SIZE_BYTES + 2048
    );
    const hugeImage = makeSizedFile(
      'huge_render.png',
      'image/png',
      MAX_DROPPED_FILE_SIZE_BYTES + 4096
    );
    const validStep = makeSizedFile('compact_plate.step', 'application/step', 4096);

    await act(async () => {
      fireEvent.change(fileInput, {
        target: { files: [hugeStep, hugeImage, validStep] },
      });
    });

    // Neither hugeStep nor hugeImage may trigger getAttachmentPath or FileReader/compress
    expect(attachments.compress).not.toHaveBeenCalled();
    expect(attachments.path).toHaveBeenCalledTimes(1);
    expect(attachments.path).toHaveBeenCalledWith(validStep);
    expect(toastErrorMock).toHaveBeenCalledTimes(2);
    expect(toastErrorMock.mock.calls[0]![0].msg).toContain('50 MB');
    expect(toastErrorMock.mock.calls[1]![0].msg).toContain('50 MB');
    const alertsInDom = screen.getAllByRole('alert');
    expect(alertsInDom.some((el) => el.textContent?.includes('50 MB'))).toBe(true);
    expect(await screen.findByText('compact_plate.step')).toBeInTheDocument();
  });
});
