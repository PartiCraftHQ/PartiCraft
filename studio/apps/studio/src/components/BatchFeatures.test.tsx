import { describe, it, expect, vi, beforeEach } from 'vitest';
import { render, screen, fireEvent, waitFor } from '@testing-library/react';
import { IntlProvider } from 'react-intl';
import React from 'react';
import MessageCopyLink from './MessageCopyLink';
import {
  ModelSwitchDivider,
  isSameModelIdentity,
  normalizeModelIdentity,
} from './ModelSwitchDivider';
import ToolCallWithResponse, { inspectedToolImages } from './ToolCallWithResponse';
import { ToolRecordSequence } from './ToolRecordSequence';
import { workToolOutcomes } from './toolActivityStatus';
import ImagePreview from './ImagePreview';
import { registerCanvasRender } from './Simulation/renderCapabilities';
import type { ToolRequestMessageContent, ToolResponseMessageContent } from '../types/message';

vi.mock('../acp/sessions', async (importOriginal) => {
  const actual = await importOriginal<typeof import('../acp/sessions')>();
  return {
    ...actual,
    acpGetSessionListItem: vi.fn().mockResolvedValue({
      id: 'sess-fullres',
      workingDir: 'C:/tmp/work',
      name: 'test',
    }),
  };
});

function withIntl(node: React.ReactNode) {
  return <IntlProvider locale="zh-CN">{node}</IntlProvider>;
}

describe('MessageCopyLink checkmark feedback', () => {
  beforeEach(() => {
    Object.assign(navigator, {
      clipboard: {
        writeText: vi.fn().mockResolvedValue(undefined),
        write: vi.fn().mockResolvedValue(undefined),
      },
    });
  });

  it('swaps copy icon to neutral Check icon on click even in iconOnly mode', async () => {
    const ref = React.createRef<HTMLDivElement>();
    render(withIntl(<MessageCopyLink text="hello world" contentRef={ref} iconOnly />));

    const button = screen.getByRole('button', { name: 'Copy' });
    expect(button.getAttribute('data-copied')).toBe('false');

    fireEvent.click(button);

    await waitFor(() => {
      expect(button.getAttribute('data-copied')).toBe('true');
    });
    expect(button.getAttribute('aria-label')).toBe('Copied!');
    expect(navigator.clipboard.writeText).toHaveBeenCalledWith('hello world');
    const svg = button.querySelector('svg');
    expect(svg?.getAttribute('class') ?? '').not.toContain('emerald');
  });
});

describe('ModelSwitchDivider', () => {
  it('normalizes provider aliases, model variants, and thinking depth', () => {
    const a = normalizeModelIdentity('deepseek', 'deepseek-flash', 'high');
    const b = normalizeModelIdentity('custom_deepseek', ' deepseek-flash ', 'HIGH');
    expect(isSameModelIdentity(a, b)).toBe(true);

    const pro = normalizeModelIdentity('deepseek', 'deepseek-v4-pro', 'high');
    expect(isSameModelIdentity(a, pro)).toBe(false);

    const low = normalizeModelIdentity('deepseek', 'deepseek-flash', 'low');
    expect(isSameModelIdentity(a, low)).toBe(false);

    const c = normalizeModelIdentity('openai', 'gpt-5.4', 'high');
    expect(isSameModelIdentity(a, c)).toBe(false);
  });

  it('renders completed and pending dividers for both model variant and thinking depth switches', () => {
    const from = { provider: 'custom_deepseek', model: 'deepseek-flash', thinkingEffort: 'high' };
    const toPro = { provider: 'custom_deepseek', model: 'deepseek-v4-pro', thinkingEffort: 'high' };

    const { rerender } = render(withIntl(<ModelSwitchDivider from={from} to={toPro} />));
    const switched = screen.getByTestId('model-switch-divider');
    expect(switched.getAttribute('data-switch-kind')).toBe('model');
    expect(switched).toHaveTextContent('DeepSeek Flash');
    expect(switched).toHaveTextContent('DeepSeek V4 Pro');
    expect(switched.textContent).toContain('Model switched');

    rerender(withIntl(<ModelSwitchDivider from={from} to={toPro} pending />));
    const pending = screen.getByTestId('model-switch-divider-pending');
    expect(pending.getAttribute('data-switch-kind')).toBe('model');
    expect(pending.textContent).toContain('Model switch pending');

    const toLow = { provider: 'custom_deepseek', model: 'deepseek-flash', thinkingEffort: 'low' };
    rerender(withIntl(<ModelSwitchDivider from={from} to={toLow} />));
    const thinkingSwitched = screen.getByTestId('model-switch-divider');
    expect(thinkingSwitched.getAttribute('data-switch-kind')).toBe('thinking');
    expect(thinkingSwitched.textContent).toContain('Thinking depth switched');
    expect(thinkingSwitched.textContent).toContain('High');
    expect(thinkingSwitched.textContent).toContain('Low');

    rerender(withIntl(<ModelSwitchDivider from={from} to={toLow} pending />));
    const thinkingPending = screen.getByTestId('model-switch-divider-pending');
    expect(thinkingPending.getAttribute('data-switch-kind')).toBe('thinking');
    expect(thinkingPending.textContent).toContain('Thinking depth switch pending');
  });
});

describe('ImagePreview full-resolution lightbox loading', () => {
  it('loads lossless original file from disk via sourcePath when rendered in lightbox', async () => {
    const fullResDataUrl = 'data:image/png;base64,FULLRESDATAURL';
    const previewDataUrl = 'data:image/jpeg;base64,SMALLTHUMBNAIL';
    const readSpy = vi.fn().mockResolvedValue({ dataUrl: fullResDataUrl });
    const electronRecord = window.electron as unknown as Record<string, unknown>;
    const prevChatImages = electronRecord.chatImages;
    electronRecord.chatImages = { read: readSpy };

    try {
      render(
        withIntl(
          <ImagePreview
            src={previewDataUrl}
            sourcePath="reports/load_settlement.png"
            sessionId="sess-fullres"
            variant="lightbox"
            alt="load_settlement.png"
          />
        )
      );

      await waitFor(() => {
        const img = screen.getByAltText('load_settlement.png') as HTMLImageElement;
        expect(img.getAttribute('data-fullres-loaded')).toBe('true');
        expect(img.src).toBe(fullResDataUrl);
      });
      expect(readSpy).toHaveBeenCalledWith({
        directory: 'C:/tmp/work',
        sessionId: 'sess-fullres',
        filePath: 'reports/load_settlement.png',
      });
    } finally {
      electronRecord.chatImages = prevChatImages;
    }
  });
});

describe('Background canvas capture hooks', () => {
  it('attaches and cleans up __particraftRenderNow and __particraftCapturePng on registered canvases', () => {
    const canvas = document.createElement('canvas');
    const renderSpy = vi.fn();
    canvas.toDataURL = vi.fn().mockReturnValue('data:image/png;base64,AAA');

    const unregister = registerCanvasRender(canvas, renderSpy);
    const hooked = canvas as HTMLCanvasElement & {
      __particraftRenderNow?: () => void;
      __particraftCapturePng?: () => string;
    };
    expect(typeof hooked.__particraftRenderNow).toBe('function');
    expect(typeof hooked.__particraftCapturePng).toBe('function');

    const dataUrl = hooked.__particraftCapturePng!();
    expect(renderSpy).toHaveBeenCalledTimes(1);
    expect(dataUrl).toBe('data:image/png;base64,AAA');

    unregister();
    expect(hooked.__particraftRenderNow).toBeUndefined();
    expect(hooked.__particraftCapturePng).toBeUndefined();
  });
});

describe('Inline inspected images in work record', () => {
  const samplePngBase64 =
    'iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mP8/5+hHgAHggJ/PchI7wAAAABJRU5ErkJggg==';

  const makeInspectCall = (id: string, sourcePath: string) => {
    const toolRequest: ToolRequestMessageContent = {
      type: 'toolRequest',
      id,
      toolCall: {
        status: 'success',
        value: {
          name: 'studio__inspect_project_image',
          arguments: { path: sourcePath },
        },
      },
    };
    const toolResponse: ToolResponseMessageContent = {
      type: 'toolResponse',
      id,
      toolResult: {
        status: 'success',
        value: {
          content: [
            {
              type: 'image',
              data: samplePngBase64,
              mimeType: 'image/png',
              annotations: { audience: ['assistant'] },
              _meta: {
                'particraft/presentation': 'diagnostic',
                'particraft/source_path': sourcePath,
              },
            },
          ],
          structuredContent: {
            image_presentation: 'diagnostic',
            image_source_path: sourcePath,
          },
        },
      },
    };
    return { toolRequest, toolResponse };
  };

  it('extracts assistant-audience diagnostic images and excludes deliverables', () => {
    const { toolResponse } = makeInspectCall('call-1', 'reports/pile_section.png');
    const images = inspectedToolImages(toolResponse);
    expect(images).toHaveLength(1);
    expect(images[0].alt).toBe('pile_section.png');
    expect(images[0].src).toContain('data:image/png;base64,');

    const deliverableResponse: ToolResponseMessageContent = {
      type: 'toolResponse',
      id: 'call-deliv',
      toolResult: {
        status: 'success',
        value: {
          content: [
            {
              type: 'image',
              data: samplePngBase64,
              mimeType: 'image/png',
              _meta: {
                'particraft/presentation': 'deliverable',
                'particraft/source_path': 'reports/final_chart.png',
              },
            },
          ],
          structuredContent: {
            image_presentation: 'deliverable',
            image_source_path: 'reports/final_chart.png',
          },
        },
      },
    };
    expect(inspectedToolImages(deliverableResponse)).toHaveLength(0);
  });

  it('shows inspected images only inside each expanded tool step', () => {
    const c1 = makeInspectCall('c1', 'reports/photo_1.png');
    const c2 = makeInspectCall('c2', 'reports/photo_2.png');

    const { unmount } = render(
      withIntl(
        <ToolCallWithResponse
          presentation="record"
          sessionId="sess-1"
          toolRequest={c1.toolRequest}
          toolResponse={c1.toolResponse}
          isCancelledMessage={false}
          isPendingApproval={false}
        />
      )
    );
    expect(screen.queryByTestId('work-record-image-strip')).toBeNull();
    fireEvent.click(screen.getByRole('button'));
    expect(screen.getByTestId('work-record-image-strip')).toHaveTextContent('photo_1.png');
    unmount();

    const calls = [
      {
        presentation: 'record' as const,
        sessionId: 'sess-1',
        toolRequest: c1.toolRequest,
        toolResponse: c1.toolResponse,
        isCancelledMessage: false,
        isPendingApproval: false,
      },
      {
        presentation: 'record' as const,
        sessionId: 'sess-1',
        toolRequest: c2.toolRequest,
        toolResponse: c2.toolResponse,
        isCancelledMessage: false,
        isPendingApproval: false,
      },
    ];
    render(withIntl(<ToolRecordSequence calls={calls} outcomes={workToolOutcomes(calls)} />));
    expect(screen.queryByTestId('work-record-image-strip')).toBeNull();
    fireEvent.click(screen.getByRole('button', { name: /×2/ }));
    expect(screen.queryByTestId('work-record-image-strip')).toBeNull();
    const [, first, second] = screen.getAllByRole('button');
    fireEvent.click(first);
    expect(screen.getByTestId('work-record-image-strip')).toHaveTextContent('photo_1.png');
    fireEvent.click(second);
    expect(screen.getAllByTestId('work-record-image-strip')[1]).toHaveTextContent('photo_2.png');
  });
});
