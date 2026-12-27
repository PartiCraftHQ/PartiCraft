import { fireEvent, render, screen, waitFor } from '@testing-library/react';
import { beforeEach, describe, expect, it, vi } from 'vitest';
import { IntlProvider } from 'react-intl';
import zhCNMessages from '../i18n/messages/zh-CN.json';
import { extractTurnDeliverables, TurnDeliverables } from './TurnDeliverables';
import ProgressiveMessageList from './ProgressiveMessageList';
import { finalizeCompletedTurns } from '../acp/adapter/tools';
import type { Message, ToolResponseMessageContent } from '../types/message';

vi.mock('../acp/sessions', () => ({
  acpGetSessionListItem: vi.fn(async (sessionId: string) => ({
    id: sessionId,
    workingDir: 'C:/Projects/ShipDemo',
  })),
}));

const zhFlatMessages = Object.fromEntries(
  Object.entries(zhCNMessages as Record<string, { defaultMessage: string }>).map(([k, v]) => [
    k,
    v.defaultMessage,
  ])
);

describe('TurnDeliverables', () => {
  const revealFile = vi.fn().mockResolvedValue(undefined);

  beforeEach(() => {
    revealFile.mockClear();
    const electronMock = window.electron as unknown as Record<string, unknown>;
    electronMock.projects = {
      ...(typeof electronMock.projects === 'object' && electronMock.projects
        ? (electronMock.projects as Record<string, unknown>)
        : {}),
      revealFile,
    };
  });

  it('extracts geometry and image deliverables from MCP rawOutput and gallery images', () => {
    const mcpWrappedResponse: ToolResponseMessageContent = {
      id: 'call-1',
      type: 'toolResponse',
      toolResult: {
        status: 'success',
        value: {
          content: [],
          isError: false,
          structuredContent: {
            isError: false,
            content: [
              {
                type: 'text',
                text: JSON.stringify({
                  status: 'succeeded',
                  task: {
                    status: 'succeeded',
                    deliverable_files: [
                      {
                        path: 'models/远洋集装箱货轮.step',
                        name: '远洋集装箱货轮.step',
                        kind: 'geometry',
                        format: 'STEP',
                        size_bytes: 16896,
                      },
                    ],
                  },
                }),
              },
            ],
          },
        },
      },
    };

    const items = extractTurnDeliverables(
      [mcpWrappedResponse],
      [
        {
          key: 'inline-only',
          src: 'data:image/png;base64,dGVzdA==',
        },
        {
          key: 'chart-1',
          src: 'data:image/png;base64,dGVzdA==',
          sourcePath: 'reports/hull_hydrostatics.png',
        },
        {
          key: 'internal-capture',
          src: '.particraft/geometry/providers/cad/captures/thumb.png',
        },
      ]
    );

    expect(items).toEqual([
      {
        path: 'models/远洋集装箱货轮.step',
        name: '远洋集装箱货轮.step',
        kind: 'geometry',
        format: 'STEP',
        sizeBytes: 16896,
      },
      {
        path: 'reports/hull_hydrostatics.png',
        name: 'hull_hydrostatics.png',
        kind: 'image',
        format: 'PNG',
        previewSrc: 'data:image/png;base64,dGVzdA==',
      },
    ]);
  });

  it('renders localized deliverables window, reveals file on click, and opens model viewport', async () => {
    const openWorkspaceSpy = vi.fn();
    window.addEventListener('open-simulation-workspace', openWorkspaceSpy);
    try {
      render(
        <IntlProvider locale="zh-CN" messages={zhFlatMessages}>
          <TurnDeliverables
            sessionId="session-ship"
            items={[
              {
                path: 'models/远洋集装箱货轮.step',
                name: '远洋集装箱货轮.step',
                kind: 'geometry',
                format: 'STEP',
                sizeBytes: 16896,
              },
            ]}
          />
        </IntlProvider>
      );

      expect(screen.getByTestId('turn-deliverables')).toBeInTheDocument();
      expect(screen.getByText('已生成 1 个文件')).toBeInTheDocument();
      expect(screen.getByText('models/')).toBeInTheDocument();
      expect(screen.getByText('远洋集装箱货轮.step')).toBeInTheDocument();
      expect(screen.getByText('STEP')).toBeInTheDocument();
      expect(screen.getByText('16.5 KB')).toBeInTheDocument();

      fireEvent.click(screen.getByTestId('turn-deliverables-view-model'));
      expect(openWorkspaceSpy).toHaveBeenCalledTimes(1);

      fireEvent.click(screen.getByTestId('turn-deliverable-item'));
      await waitFor(() => {
        expect(revealFile).toHaveBeenCalledWith(
          'C:/Projects/ShipDemo',
          'session-ship',
          'models/远洋集装箱货轮.step'
        );
      });
    } finally {
      window.removeEventListener('open-simulation-workspace', openWorkspaceSpy);
    }
  });

  it('collapses deliverables beyond 3 files, renders custom icons for rich file types, and toggles full list', () => {
    render(
      <IntlProvider locale="zh-CN" messages={zhFlatMessages}>
        <TurnDeliverables
          sessionId="session-ship"
          items={[
            { path: 'models/hull.step', name: 'hull.step', kind: 'geometry', format: 'STEP', sizeBytes: 1024 * 1024 },
            { path: 'results/forces.xlsx', name: 'forces.xlsx', kind: 'spreadsheet', format: 'XLSX', sizeBytes: 42 * 1024 },
            { path: 'reports/summary.pdf', name: 'summary.pdf', kind: 'pdf', format: 'PDF', sizeBytes: 310 * 1024 },
            { path: 'reports/notes.docx', name: 'notes.docx', kind: 'document', format: 'DOCX', sizeBytes: 88 * 1024 },
            { path: 'reports/front.png', name: 'front.png', kind: 'image', format: 'PNG', sizeBytes: 64 * 1024 },
            { path: 'videos/wave.gif', name: 'wave.gif', kind: 'gif', format: 'GIF', sizeBytes: 180 * 1024 },
            { path: 'videos/sim.mp4', name: 'sim.mp4', kind: 'video', format: 'MP4', sizeBytes: 2.4 * 1024 * 1024 },
          ]}
        />
      </IntlProvider>
    );

    expect(screen.getByText('已生成 7 个文件')).toBeInTheDocument();
    expect(screen.getAllByTestId('turn-deliverable-item')).toHaveLength(3);
    const toggle = screen.getByTestId('turn-deliverables-toggle');
    expect(toggle).toHaveTextContent('展开其余 4 个文件');

    fireEvent.click(toggle);
    const rows = screen.getAllByTestId('turn-deliverable-item');
    expect(rows).toHaveLength(7);
    expect(rows.map((row) => row.getAttribute('data-deliverable-kind'))).toEqual([
      'geometry',
      'spreadsheet',
      'pdf',
      'document',
      'image',
      'gif',
      'video',
    ]);
    expect(toggle).toHaveTextContent('收起文件列表');
  });

  it('auto-collapses interleaved work record and renders deliverables at the end of completed turn', () => {
    const rawMessages: Message[] = [
      {
        id: 'u1',
        role: 'user',
        created: 100,
        content: [{ type: 'text', text: '创建远洋集装箱货轮几何模型' }],
        metadata: { userVisible: true, agentVisible: true },
      },
      {
        id: 'a-step-1',
        role: 'assistant',
        created: 101,
        content: [
          { type: 'text', text: '正在构建海域水体与流线型船体主体。' },
          {
            id: 'tc-1',
            type: 'toolRequest',
            toolCall: {
              status: 'success',
              value: {
                name: 'particraft_studio__run_project_python',
                arguments: { title: '构建海域与船体主体', code: 'print(1)' },
              },
            },
          },
        ],
        metadata: { userVisible: true, agentVisible: true, messageChannel: 'commentary' },
      },
      {
        id: 'r-1',
        role: 'user',
        created: 102,
        content: [
          {
            id: 'tc-1',
            type: 'toolResponse',
            toolResult: {
              status: 'success',
              value: {
                content: [{ type: 'text', text: '{"status":"succeeded"}' }],
                isError: false,
              },
            },
          },
        ],
        metadata: { userVisible: true, agentVisible: true },
      },
      {
        id: 'a-step-2',
        role: 'assistant',
        created: 103,
        content: [
          { type: 'text', text: '正在装配尾部驾驶楼、烟囱与甲板集装箱阵列。' },
          {
            id: 'tc-2',
            type: 'toolRequest',
            toolCall: {
              status: 'success',
              value: {
                name: 'particraft_studio__run_project_python',
                arguments: { title: '装配上层建筑与集装箱阵列', code: 'print(2)' },
              },
            },
          },
        ],
        metadata: { userVisible: true, agentVisible: true, messageChannel: 'commentary' },
      },
      {
        id: 'r-2',
        role: 'user',
        created: 104,
        content: [
          {
            id: 'tc-2',
            type: 'toolResponse',
            toolResult: {
              status: 'success',
              value: {
                content: [],
                isError: false,
                structuredContent: {
                  isError: false,
                  content: [
                    {
                      type: 'text',
                      text: JSON.stringify({
                        status: 'succeeded',
                        deliverable_files: [
                          {
                            path: 'models/远洋集装箱货轮.step',
                            name: '远洋集装箱货轮.step',
                            kind: 'geometry',
                            format: 'STEP',
                            size_bytes: 24576,
                          },
                        ],
                      }),
                    },
                  ],
                },
              },
            },
          },
        ],
        metadata: { userVisible: true, agentVisible: true },
      },
      {
        id: 'a-final',
        role: 'assistant',
        created: 105,
        content: [{ type: 'text', text: '远洋集装箱货轮三维几何模型已构建完成。' }],
        metadata: { userVisible: true, agentVisible: true },
      },
    ];

    finalizeCompletedTurns(rawMessages, false);

    render(
      <IntlProvider locale="zh-CN" messages={zhFlatMessages}>
        <ProgressiveMessageList
          messages={rawMessages}
          sessionId="session-ship"
          isUserMessage={(m) => m.role === 'user'}
          isStreamingMessage={false}
        />
      </IntlProvider>
    );

    const workRecordGroup = screen.getByTestId('tool-activity-group');
    const toggleBtn = workRecordGroup.querySelector('button');
    expect(toggleBtn).toHaveAttribute('aria-expanded', 'false');

    expect(screen.getByText('远洋集装箱货轮三维几何模型已构建完成。')).toBeVisible();
    expect(screen.getByTestId('turn-deliverables')).toBeVisible();
    expect(screen.getByText('远洋集装箱货轮.step')).toBeVisible();
  });

  it('hides internal models/.revisions/ prefix in display while preserving real path for reveal', async () => {
    render(
      <IntlProvider locale="zh-CN" messages={zhFlatMessages}>
        <TurnDeliverables
          sessionId="session-dam"
          items={[
            {
              path: 'models/.revisions/重力坝泄洪闸-r2.step',
              name: '重力坝泄洪闸-r2.step',
              kind: 'geometry',
              format: 'STEP',
              sizeBytes: 32768,
            },
          ]}
        />
      </IntlProvider>
    );

    expect(screen.getByText('models/')).toBeInTheDocument();
    expect(screen.queryByText(/\.revisions/i)).not.toBeInTheDocument();
    expect(screen.getByText('重力坝泄洪闸-r2.step')).toBeInTheDocument();

    fireEvent.click(screen.getByTestId('turn-deliverable-item'));
    await waitFor(() => {
      expect(revealFile).toHaveBeenCalledWith(
        'C:/Projects/ShipDemo',
        'session-dam',
        'models/.revisions/重力坝泄洪闸-r2.step'
      );
    });
  });
});
