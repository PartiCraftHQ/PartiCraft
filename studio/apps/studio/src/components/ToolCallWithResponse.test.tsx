import { fireEvent, render, screen } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { beforeEach, describe, expect, it, vi } from 'vitest';
import { IntlTestWrapper } from '../i18n/test-utils';
import type {
  Message,
  NotificationEvent,
  ToolRequestMessageContent,
  ToolResponseMessageContent,
} from '../types/message';
import { getAnyToolConfirmationData } from '../types/message';
import { resolveAcpPermissionRequest } from '../acp/permissionRequests';
import ToolCallWithResponse from './ToolCallWithResponse';
import { FinalImageSourcesContext } from './imagePresentation';
import { ToolActivityGroup } from './ToolActivityGroup';
import { IntlProvider } from 'react-intl';
import zhMessages from '../i18n/compiled/zh-CN.json';
import { SystemNotificationInline } from './context_management/SystemNotificationInline';

vi.mock('../acp/permissionRequests', () => ({
  resolveAcpPermissionRequest: vi.fn(),
}));

const toolRequest: ToolRequestMessageContent = {
  type: 'toolRequest',
  id: 'tool-1',
  toolCall: {
    status: 'success',
    value: {
      name: 'developer__shell',
      arguments: {
        command: 'build',
      },
    },
  },
};

const liveOutputNotification: NotificationEvent = {
  type: 'Notification',
  request_id: 'tool-1',
  message: {
    method: 'particraft/live_output',
    params: {
      sequence: 1,
      chunks: [
        {
          stream: 'stdout',
          output: 'starting\n',
        },
        {
          stream: 'stderr',
          output: 'checking\n',
        },
      ],
      truncated: false,
    },
  },
};

const toolResponse: ToolResponseMessageContent = {
  type: 'toolResponse',
  id: 'tool-1',
  toolResult: {
    status: 'success',
    value: {
      content: [
        {
          type: 'text',
          text: 'final result',
        },
      ],
      isError: false,
    },
  },
};

const failedToolResponse: ToolResponseMessageContent = {
  type: 'toolResponse',
  id: 'tool-1',
  toolResult: {
    status: 'success',
    value: {
      content: [
        {
          type: 'text',
          text: 'this output is important',
        },
      ],
      isError: true,
    },
  },
};

const upgradeRequest: ToolRequestMessageContent = {
  ...toolRequest,
  toolCall: {
    status: 'success',
    value: {
      name: 'request_model_upgrade',
      arguments: {
        target: 'deep',
        reason: 'complex_constraints',
        evidence_tool_call_ids: ['internal-evidence-id'],
      },
    },
  },
};
const upgradeResponse: ToolResponseMessageContent = {
  ...toolResponse,
  toolResult: {
    status: 'success',
    value: {
      isError: false,
      content: [
        {
          type: 'text',
          text: JSON.stringify({
            status: 'queued',
            target: 'deep',
            routeRevision: 37,
            continuation: 'INTERNAL_HANDOFF_PROTOCOL',
          }),
        },
      ],
    },
  },
};

it('keeps a queued depth request distinct from the transient host update', () => {
  const content = (applied = false) => (
    <>
      <ToolCallWithResponse
        isCancelledMessage={false}
        isPendingApproval={false}
        toolRequest={upgradeRequest}
        toolResponse={upgradeResponse}
      />
      {applied && (
        <SystemNotificationInline
          notification={{
            notificationType: 'inlineMessage',
            msg: 'RAW_NOTICE',
            data: {
              operation: 'smart_routing',
              routing: {
                policy: 'smart',
                available: true,
                profile: 'deep',
                modelId: 'deepseek-v4-pro',
                thinkingEffort: 'high',
                reason: 'complex_constraints',
                logicalTaskId: 'internal-task-id',
                routeRevision: 38,
                promotionCount: 1,
              },
            },
          }}
        />
      )}
    </>
  );
  const view = render(content(), { wrapper: IntlTestWrapper });
  const row = screen.getByRole('button', { name: 'Adjust analysis depth' });
  expect(row).not.toHaveTextContent('Completed');
  fireEvent.click(row);
  expect(screen.getByText('High')).toBeVisible();
  expect(screen.getByText('The task has complex constraints')).toBeVisible();
  expect(
    screen.getByText('Requested; waiting for the current operations to finish before handoff.')
  ).toBeVisible();
  expect(screen.queryByTestId('smart-routing-notice')).toBeNull();
  expect(document.body.textContent).not.toContain('INTERNAL_HANDOFF_PROTOCOL');
  expect(document.body.textContent).not.toContain('internal-evidence-id');
  view.rerender(content(true));
  expect(screen.queryByTestId('smart-routing-notice')).toBeNull();
  expect(document.body.textContent).not.toContain('RAW_NOTICE');
  expect(row).toHaveAttribute('aria-description', 'Requested');
});

it('does not treat an unknown tool receipt or reason as an applied routing fact and retains raw data only in technical details', () => {
  const request = {
    ...upgradeRequest,
    toolCall: {
      status: 'success' as const,
      value: {
        name: 'request_model_upgrade',
        arguments: { target: 'UNKNOWN_TARGET', reason: 'UNKNOWN_REASON' },
      },
    },
  };
  const response = {
    ...upgradeResponse,
    toolResult: {
      status: 'success' as const,
      value: {
        isError: false,
        content: [
          { type: 'text' as const, text: '{"status":"applied","target":"UNKNOWN_TARGET"}' },
        ],
      },
    },
  };
  render(
    <ToolCallWithResponse
      isCancelledMessage={false}
      isPendingApproval={false}
      toolRequest={request}
      toolResponse={response}
    />,
    { wrapper: IntlTestWrapper }
  );
  const row = screen.getByRole('button', { name: 'Adjust analysis depth' });
  expect(row).toHaveAttribute('aria-description', 'No confirmed result');
  fireEvent.click(row);
  expect(screen.getByText('No handoff has been confirmed.')).toBeVisible();
  expect(screen.queryByText('Further analysis is needed')).toBeNull();
  expect(screen.queryByTestId('smart-routing-notice')).toBeNull();
  expect(document.body.textContent).not.toContain('UNKNOWN_TARGET');
  expect(document.body.textContent).not.toContain('UNKNOWN_REASON');
  fireEvent.click(screen.getByRole('button', { name: 'Technical details' }));
  expect(document.body.textContent).toContain('UNKNOWN_TARGET');
  expect(document.body.textContent).toContain('UNKNOWN_REASON');
});

function renderToolCall(response?: ToolResponseMessageContent) {
  const view = render(
    <ToolCallWithResponse
      isCancelledMessage={false}
      isPendingApproval={false}
      toolRequest={toolRequest}
      toolResponse={response}
      notifications={[liveOutputNotification]}
      isStreamingMessage={!response}
    />,
    { wrapper: IntlTestWrapper }
  );
  expandTechnicalDetails();
  return view;
}

function expandTechnicalDetails() {
  fireEvent.click(screen.getByRole('button', { name: /Run project script/ }));
  fireEvent.click(screen.getByRole('button', { name: 'Technical details' }));
}

describe('native geometry activity labels', () => {
  it.each(['all', 'record'] as const)(
    'uses the same quiet status and readable details for %s, including legacy screenshot rows',
    async (presentation) => {
      const { container } = render(
        <ToolCallWithResponse
          presentation={presentation}
          isCancelledMessage={false}
          isPendingApproval={false}
          toolRequest={toolRequest}
          toolResponse={failedToolResponse}
        />,
        { wrapper: IntlTestWrapper }
      );
      expect(container.querySelector('[data-outcome="error"]')).toBeInTheDocument();
      expect(screen.queryByLabelText(/Tool status:/)).not.toBeInTheDocument();
      expect(screen.queryByText('this output is important')).not.toBeInTheDocument();
      const trigger = screen.getByRole('button', { name: /Run project script/ });
      expect(trigger).not.toHaveTextContent('Failed');
      expect(trigger).toHaveAttribute('aria-description', 'Failed');
      expect(trigger.querySelector('.lucide-chevron-right')).toBeNull();
      await userEvent.click(trigger);
      expect(screen.getByTestId('tool-readable-details')).toBeVisible();
      expect(screen.queryByText('this output is important')).not.toBeInTheDocument();
      await userEvent.click(screen.getByRole('button', { name: 'Technical details' }));
      expect(screen.getByText('this output is important')).toBeVisible();
    }
  );

  it.each([
    ['resources__load_skill', { skill_name: 'native-modeling' }],
    ['developer__text_editor', { command: 'view', path: 'C:/engine/skills/native/SKILL.md' }],
    ['resources__load', { uri: 'skill://native-modeling' }],
  ])('calls built-in references interface documentation: %s', (name, args) => {
    render(
      <IntlProvider locale="zh-CN" messages={zhMessages}>
        <ToolCallWithResponse
          isCancelledMessage={false}
          isPendingApproval={false}
          toolRequest={{
            ...toolRequest,
            toolCall: { status: 'success', value: { name, arguments: args } },
          }}
          toolResponse={toolResponse}
        />
      </IntlProvider>
    );
    expect(screen.getByRole('button', { name: /读取接口说明/ })).toBeInTheDocument();
  });

  it.each([
    ['get_geometry_environment', '检查建模环境'],
    ['request_decision', '请求确认'],
    ['run_native_geometry', '执行原生建模脚本'],
    ['import_native_geometry', '导入几何'],
    ['get_geometry_task', '检查建模进度'],
    ['cancel_geometry_task', '取消建模'],
    ['run_project_python', '运行项目脚本'],
    ['get_project_python_task', '检查项目任务进度'],
    ['cancel_project_python_task', '取消项目任务'],
    ['create_cartesian_grid', '生成正交网格'],
    ['fill_geometry_particles', '生成内部粒子'],
    ['get_discretization_task', '检查离散化进度'],
    ['cancel_discretization_task', '取消离散化'],
    ['resume_discretization_task', '恢复离散任务'],
    ['show_discretization', '显示网格与粒子'],
    ['get_solver_capabilities', '查看仿真能力'],
    ['get_solver_profile', '读取文件'],
    ['register_solver_asset', '读取资源'],
    ['validate_solver_input', '校验仿真输入'],
    ['submit_solver_job', '计算当前模型'],
    ['get_solver_job', '查看计算进度'],
    ['cancel_solver_job', '取消计算'],
    ['get_solver_results', '查看计算结果'],
    ['show_solver_result', '查看计算结果'],
    ['set_workspace_mode', '切换工作区'],
  ])('shows readable Chinese activity for %s', (toolName, label) => {
    render(
      <IntlProvider locale="zh-CN" messages={zhMessages}>
        <ToolCallWithResponse
          isCancelledMessage={false}
          isPendingApproval={false}
          toolRequest={{
            ...toolRequest,
            toolCall: {
              status: 'success',
              value: {
                name: `mpm-solver-api__${toolName}`,
                arguments: {},
              },
            },
          }}
          toolResponse={toolResponse}
        />
      </IntlProvider>
    );
    expect(screen.getByText(label)).toBeInTheDocument();
    expect(screen.queryByText(toolName)).not.toBeInTheDocument();
  });

  it.each([
    ['get_workflow', '检查工程状态'],
    ['get_precision_cad_capabilities', '读取精确建模能力'],
    ['list_precision_cad_documents', '列出精确建模文档'],
    ['get_solver_capabilities', '查看仿真能力'],
    ['interpret_user_request', '记录任务意图'],
    ['create_precision_cad_model', '创建精确三维模型'],
    ['get_environment_capabilities', '检查显卡与计算环境'],
    ['configure_gpu_rendering', '配置 GPU 渲染与视图'],
  ])('shows readable Chinese activity for unprefixed independent-agent tool %s', (toolName, label) => {
    render(
      <IntlProvider locale="zh-CN" messages={zhMessages}>
        <ToolCallWithResponse
          isCancelledMessage={false}
          isPendingApproval={false}
          toolRequest={{
            ...toolRequest,
            toolCall: {
              status: 'success',
              value: {
                name: toolName,
                arguments: {},
              },
            },
          }}
          toolResponse={toolResponse}
        />
      </IntlProvider>
    );
    expect(screen.getByText(label)).toBeInTheDocument();
    expect(screen.queryByText('使用工具')).not.toBeInTheDocument();
  });
});

describe('ToolCallWithResponse live output', () => {
  beforeEach(() => {
    vi.mocked(window.electron.getSetting).mockResolvedValue('detailed');
  });

  it('renders raw live output while running and replaces it with the final result', async () => {
    const { rerender } = renderToolCall();

    expect(screen.getByText(/starting/)).toHaveTextContent('starting checking');
    expect(screen.queryByText(/stdout|stderr/)).not.toBeInTheDocument();

    rerender(
      <ToolCallWithResponse
        isCancelledMessage={false}
        toolRequest={toolRequest}
        toolResponse={toolResponse}
        notifications={[liveOutputNotification]}
        isStreamingMessage={false}
        isPendingApproval={false}
      />
    );

    expect(screen.queryByText(/starting/)).not.toBeInTheDocument();
    expect(await screen.findByText('final result')).toBeInTheDocument();
  });

  it('renders output from a failed tool call', async () => {
    renderToolCall(failedToolResponse);

    expect(await screen.findByText('this output is important')).toBeInTheDocument();
  });

  it('keeps a malformed request and its actual error visible without requiring value', () => {
    render(
      <ToolCallWithResponse
        isCancelledMessage={false}
        isPendingApproval={false}
        toolRequest={{
          ...toolRequest,
          toolCall: {
            status: 'error',
            error: '-32602: The model produced malformed tool arguments.',
          },
        }}
      />,
      { wrapper: IntlTestWrapper }
    );

    expect(screen.getByRole('alert')).toHaveTextContent('Tool request is incomplete or invalid.');
    expect(
      screen.getByText('-32602: The model produced malformed tool arguments.')
    ).toBeInTheDocument();
    expect(screen.queryByLabelText('Tool status: success')).not.toBeInTheDocument();
  });

  it.each([{ status: 'success' }, { status: 'success', value: {} }])(
    'does not crash or report success for an incomplete receipt %j',
    (toolResult) => {
      renderToolCall({ ...toolResponse, toolResult });
      expect(screen.getByRole('status')).toHaveTextContent(
        'The tool returned an incomplete result.'
      );
      expect(screen.getByRole('button', { name: /Run project script/ })).toHaveAttribute('aria-description', 'No confirmed result');
    }
  );

  it('keeps approval status accessible without adding text to the step', () => {
    render(
      <ToolCallWithResponse
        presentation="record"
        toolRequest={toolRequest}
        isCancelledMessage={false}
        isPendingApproval
      />,
      { wrapper: IntlTestWrapper }
    );
    const trigger = screen.getByRole('button', { name: /Run project script/ });
    expect(trigger).toHaveAttribute('aria-description', 'Waiting for approval');
    expect(trigger).not.toHaveTextContent('Waiting for approval');
    expect(trigger.querySelector('[data-outcome="pending"]')).toBeVisible();
  });

  it('does not turn a missing receipt into success when streaming ends', () => {
    render(
      <ToolCallWithResponse
        isCancelledMessage={false}
        isPendingApproval={false}
        toolRequest={toolRequest}
        isStreamingMessage={false}
      />,
      { wrapper: IntlTestWrapper }
    );
    expect(screen.getByRole('button', { name: /Run project script/ })).toHaveAttribute('aria-description', 'No confirmed result');
    expandTechnicalDetails();
    expect(screen.getByRole('status')).toHaveTextContent(
      'No tool result was received.'
    );
  });

  it('distinguishes cancellation without a receipt from a tool failure', () => {
    render(
      <ToolCallWithResponse
        isCancelledMessage
        isPendingApproval={false}
        toolRequest={toolRequest}
        isStreamingMessage={false}
      />,
      { wrapper: IntlTestWrapper }
    );
    expandTechnicalDetails();
    expect(screen.getByRole('status')).toHaveTextContent(
      'The operation was cancelled before a tool result was received.'
    );
    expect(screen.getByRole('button', { name: /Run project script/ })).toHaveAttribute('aria-description', 'No confirmed result');
    expect(screen.queryByText('Failed')).not.toBeInTheDocument();
  });

  it('accepts an explicitly successful empty receipt', () => {
    renderToolCall({
      ...toolResponse,
      toolResult: { status: 'success', value: { content: [], isError: false } },
    });
    expect(document.querySelector('[data-outcome="success"]')).toBeInTheDocument();
    expect(screen.queryByText('Completed')).not.toBeInTheDocument();
    expect(screen.queryByRole('status')).not.toBeInTheDocument();
  });

  it('preserves an actual failed receipt even if the prompt was cancelled afterwards', async () => {
    render(
      <ToolCallWithResponse
        isCancelledMessage
        isPendingApproval={false}
        toolRequest={toolRequest}
        toolResponse={failedToolResponse}
        isStreamingMessage={false}
      />,
      { wrapper: IntlTestWrapper }
    );
    expect(screen.getByRole('button', { name: /Run project script/ })).toHaveAttribute('aria-description', 'Failed');
    expandTechnicalDetails();
    expect(await screen.findByText('this output is important')).toBeInTheDocument();
  });

  it('shows a user image once and keeps assistant-only result data out of the chat', async () => {
    renderToolCall({
      type: 'toolResponse',
      id: 'tool-1',
      toolResult: {
        status: 'success',
        value: {
          content: [
            { type: 'text', text: 'Image attached' },
            {
              type: 'text',
              text: 'private-result-metadata',
              annotations: { audience: ['assistant'] },
            },
            {
              type: 'image',
              data: 'aW1hZ2U=',
              mimeType: 'image/png',
              annotations: { audience: ['user'] },
              _meta: { 'particraft/presentation': 'deliverable' },
            },
          ],
          isError: false,
        },
      },
    });
    expect(await screen.findAllByRole('img')).toHaveLength(1);
    expect(screen.queryByText('private-result-metadata')).not.toBeInTheDocument();
  });

  it('passes the current ACP permission generation through inline approval', async () => {
    const permissionMessage: Message = {
      content: [
        {
          type: 'actionRequired',
          data: {
            actionType: 'toolConfirmation',
            arguments: { command: 'build' },
            generation: 'permission-generation-1',
            id: 'tool-1',
            toolName: 'developer__shell',
          },
        },
      ],
      created: 0,
      metadata: { agentVisible: true, userVisible: true },
      role: 'assistant',
    };

    render(
      <ToolCallWithResponse
        sessionId="session-1"
        isCancelledMessage={false}
        toolRequest={toolRequest}
        isPendingApproval
        confirmationContent={getAnyToolConfirmationData(permissionMessage)}
      />,
      { wrapper: IntlTestWrapper }
    );

    await userEvent.click(screen.getByRole('button', { name: 'Allow Once' }));

    expect(resolveAcpPermissionRequest).toHaveBeenCalledWith(
      'session-1',
      'tool-1',
      'permission-generation-1',
      'allow_once'
    );
  });
});

it('does not place diagnostic or historical unclassified tool images in chat', () => {
  const response = {
    ...toolResponse,
    toolResult: {
      status: 'success',
      value: {
        content: [
          {
            type: 'image',
            data: 'aW1hZ2U=',
            mimeType: 'image/png',
            annotations: { audience: ['user'] },
          },
          {
            type: 'image',
            data: 'aW1hZ2U=',
            mimeType: 'image/png',
            annotations: { audience: ['assistant', 'user'] },
            _meta: { 'particraft/presentation': 'diagnostic' },
          },
        ],
      },
    },
  } as ToolResponseMessageContent;
  render(
    <ToolCallWithResponse
      sessionId="session-1"
      isCancelledMessage={false}
      isPendingApproval={false}
      toolRequest={toolRequest}
      toolResponse={response}
    />,
    { wrapper: IntlTestWrapper }
  );
  expect(screen.queryByRole('img')).not.toBeInTheDocument();
});

it('does not repeat a deliverable already embedded by the final Markdown answer', () => {
  const response = {
    ...toolResponse,
    toolResult: {
      status: 'success',
      value: {
        content: [
          {
            type: 'image',
            data: 'aW1hZ2U=',
            mimeType: 'image/png',
            _meta: {
              'particraft/presentation': 'deliverable',
              'particraft/source_path': 'F:/project/reports/压力.png',
            },
          },
        ],
      },
    },
  } as ToolResponseMessageContent;
  render(
    <FinalImageSourcesContext.Provider value={new Set(['reports/压力.png'])}>
      <ToolCallWithResponse
        sessionId="session-1"
        isCancelledMessage={false}
        isPendingApproval={false}
        toolRequest={toolRequest}
        toolResponse={response}
      />
    </FinalImageSourcesContext.Provider>,
    { wrapper: IntlTestWrapper }
  );
  expect(screen.queryByRole('img')).not.toBeInTheDocument();
});

it('preserves explicit image intent from the public structured receipt when ACP strips image metadata', () => {
  const response = {
    ...toolResponse,
    toolResult: {
      status: 'success',
      value: {
        structuredContent: {
          image_presentation: 'deliverable',
          image_source_path: 'reports/正式图.png',
        },
        content: [{ type: 'image', data: 'aW1hZ2U=', mimeType: 'image/png' }],
      },
    },
  } as ToolResponseMessageContent;
  renderToolCall(response);
  expect(screen.getAllByRole('img')).toHaveLength(1);
  expect(screen.getByRole('img').closest('[data-image-presentation]')).toHaveAttribute(
    'data-image-presentation',
    'thumbnail'
  );
});

it('lazily exposes complete structured diagnostics only after the work record and result are requested', async () => {
  const diagnostic = {
    task: {
      error: 'shape is invalid',
      traceback: 'Traceback\n' + 'DETAIL '.repeat(25_000) + '\nEND_OF_DIAGNOSTIC',
    },
  };
  const serialize = vi.fn(() => diagnostic);
  const structured = { toJSON: serialize };
  const response: ToolResponseMessageContent = {
    ...toolResponse,
    toolResult: {
      status: 'success',
      value: {
        isError: true,
        content: [{ type: 'text', text: 'Native operation failed; inspect the diagnostic.' }],
        structuredContent: structured,
      },
    },
  };
  const user = userEvent.setup();
  render(
    <ToolActivityGroup count={1} running={false} errorCount={1} attachments={null}>
      <ToolCallWithResponse
        presentation="record"
        sessionId="session-1"
        isCancelledMessage={false}
        isPendingApproval={false}
        toolRequest={toolRequest}
        toolResponse={response}
      />
    </ToolActivityGroup>,
    { wrapper: IntlTestWrapper }
  );
  expect(serialize).not.toHaveBeenCalled();
  expect(screen.queryByRole('button', { name: 'Structured result' })).not.toBeInTheDocument();
  await user.click(screen.getByRole('button', { name: 'Work history' }));
  const failedStep = screen.getByRole('button', { name: /Run project script/ });
  expect(failedStep).toHaveAttribute('aria-expanded', 'false');
  expect(
    screen.queryByText('Native operation failed; inspect the diagnostic.')
  ).not.toBeInTheDocument();
  await user.click(failedStep);
  expect(screen.getByTestId('tool-readable-details')).toBeVisible();
  expect(
    screen.queryByText('Native operation failed; inspect the diagnostic.')
  ).not.toBeInTheDocument();
  await user.click(screen.getByRole('button', { name: 'Technical details' }));
  expect(screen.getByText('Native operation failed; inspect the diagnostic.')).toBeVisible();
  expect(serialize).not.toHaveBeenCalled();
  expect(screen.queryByTestId('structured-tool-result')).not.toBeInTheDocument();
  await user.click(screen.getByRole('button', { name: 'Structured result' }));
  expect(serialize).toHaveBeenCalledTimes(1);
  expect(screen.getByTestId('structured-tool-result').textContent).toBe(
    JSON.stringify(diagnostic, null, 2)
  );
  expect(screen.getByTestId('structured-tool-result')).toHaveTextContent('END_OF_DIAGNOSTIC');
  await user.click(screen.getByRole('button', { name: 'Structured result' }));
  expect(screen.queryByTestId('structured-tool-result')).not.toBeInTheDocument();
});

it('shows structured counts and false values without interpreting them as an execution failure', async () => {
  const structured = { particle_count: 0, valid: false, requested_diameter: 6 };
  const response: ToolResponseMessageContent = {
    ...toolResponse,
    toolResult: {
      status: 'success',
      value: { isError: false, content: [], structuredContent: structured },
    },
  };
  const user = userEvent.setup();
  render(
    <ToolCallWithResponse
      presentation="record"
      sessionId="session-1"
      isCancelledMessage={false}
      isPendingApproval={false}
      toolRequest={toolRequest}
      toolResponse={response}
    />,
    { wrapper: IntlTestWrapper }
  );
  const step = screen.getByRole('button', { name: /Run project script/ });
  await user.click(step);
  expect(screen.getByText('Interior particles')).toBeVisible();
  expect(screen.getByText('0')).toBeVisible();
  await user.click(screen.getByRole('button', { name: 'Technical details' }));
  await user.click(screen.getByRole('button', { name: 'Structured result' }));
  expect(screen.getByTestId('structured-tool-result').textContent).toBe(
    JSON.stringify(structured, null, 2)
  );
  expect(step).not.toHaveTextContent('Completed');
  expect(screen.queryByText('Failed')).not.toBeInTheDocument();
});

it.each(['mpm-solver-api', 'mpmsolverapi'])(
  'shows %s numeric checks and a false mathematical result as a successful tool call',
  (extension) => {
    const args = {
      bindings: { radius: 5 },
      expressions: [
        { name: 'area', expression: 'pi*radius**2' },
        { name: 'positive', expression: 'area>0' },
        { name: 'negative', expression: 'area<0' },
      ],
    };
    const receipt = {
      ok: true,
      status: 'completed',
      bindings: args.bindings,
      results: [
        { ...args.expressions[0], value: 78.53981633974483 },
        { ...args.expressions[1], value: true },
        { ...args.expressions[2], value: false },
      ],
      numeric_semantics: 'IEEE754 binary64',
      trace_id: 'INTERNAL_NUMERIC_ID',
    };
    const request: ToolRequestMessageContent = {
      ...toolRequest,
      toolCall: {
        status: 'success',
        value: { name: `${extension}__evaluate_numeric_expressions`, arguments: args },
      },
    };
    const response: ToolResponseMessageContent = {
      ...toolResponse,
      toolResult: {
        status: 'success',
        value: {
          isError: false,
          content: [
            { type: 'text', text: 'Operation completed.' },
            { type: 'text', text: JSON.stringify(receipt) },
          ],
        },
      },
    };
    const { container } = render(
      <ToolCallWithResponse
        isCancelledMessage={false}
        isPendingApproval={false}
        toolRequest={request}
        toolResponse={response}
      />,
      { wrapper: IntlTestWrapper }
    );
    const row = screen.getByRole('button', { name: /Check numerical values/ });
    expect(container.querySelector('[data-outcome="success"]')).toBeInTheDocument();
    expect(container.querySelector('[data-outcome="error"]')).not.toBeInTheDocument();
    fireEvent.click(row);
    expect(screen.getByText('radius = 5')).toBeVisible();
    expect(screen.getByText('area: pi*radius**2 = 78.53981633974483')).toBeVisible();
    expect(screen.getByText('positive: area>0 = True')).toBeVisible();
    expect(screen.getByText('negative: area<0 = False')).toBeVisible();
    expect(screen.queryByText('Numerical expressions evaluated.')).toBeNull();
    expect(screen.queryByText(/engineering feasibility/)).toBeNull();
    expect(document.body.textContent).not.toContain('INTERNAL_NUMERIC_ID');
    expect(row).not.toHaveTextContent('Completed');
    expect(response.toolResult).toMatchObject({ value: { isError: false } });
    fireEvent.click(screen.getByRole('button', { name: 'Technical details' }));
    expect(document.body.textContent).toContain('INTERNAL_NUMERIC_ID');
  }
);

it.each(['inspect_image', 'reader__inspect_image'])(
  'uses a readable %s action and leaves opaque source identities in technical details',
  (name) => {
    const receipt = {
      operation: 'inspect_image',
      status: 'completed',
      source_images: [
        {
          image_id: 'OPAQUE_IMAGE_HASH_ID',
          source_message_id: 'SOURCE_MESSAGE_ID',
          content_hash: 'LONG_CONTENT_HASH',
          mime_type: 'image/png',
        },
      ],
      reader: { model_id: 'deepseek-flash', thinking_effort: 'low' },
      literal_observation: {
        views: [
          {
            visible_label: 'TOP VIEW',
            outline: 'Rectangular outline',
            dimension_annotations: ['30', '40'],
            circles_or_arcs: ['D10 circle'],
            hidden_or_center_lines: ['Center lines'],
          },
        ],
        other_visible_text: ['D10 THRU'],
        uncertainties: ['The units are not legible.'],
      },
      limitations: 'RAW_PROTOCOL_LIMITATION',
    };
    const request: ToolRequestMessageContent = {
      ...toolRequest,
      toolCall: {
        status: 'success',
        value: {
          name,
          arguments: { image_ids: ['OPAQUE_IMAGE_HASH_ID'], focus: 'Read the visible dimensions.' },
        },
      },
    };
    const response: ToolResponseMessageContent = {
      ...toolResponse,
      toolResult: {
        status: 'success',
        value: {
          isError: false,
          content: [{ type: 'text', text: JSON.stringify(receipt) }],
        },
      },
    };
    render(
      <ToolCallWithResponse
        toolRequest={request}
        toolResponse={response}
        isCancelledMessage={false}
        isPendingApproval={false}
      />,
      { wrapper: IntlTestWrapper }
    );
    fireEvent.click(screen.getByRole('button', { name: /Inspect image/ }));
    expect(screen.getByText('Image 1 · PNG')).toBeVisible();
    expect(screen.getByText('Read the visible dimensions.')).toBeVisible();
    expect(screen.getByText('TOP VIEW')).toBeVisible();
    expect(screen.getByTestId('image-view-observation')).toHaveTextContent('30；40');
    expect(screen.getByText('The units are not legible.')).toBeVisible();
    expect(screen.queryByText(/Read by Flash/)).toBeNull();
    expect(document.body.textContent).not.toContain('OPAQUE_IMAGE_HASH_ID');
    expect(document.body.textContent).not.toContain('LONG_CONTENT_HASH');
    expect(document.body.textContent).not.toContain('SOURCE_MESSAGE_ID');
    expect(document.body.textContent).not.toContain('RAW_PROTOCOL_LIMITATION');
    fireEvent.click(screen.getByRole('button', { name: 'Technical details' }));
    expect(document.body.textContent).toContain('OPAQUE_IMAGE_HASH_ID');
    expect(document.body.textContent).toContain('LONG_CONTENT_HASH');
  }
);
