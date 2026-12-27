import { fireEvent, render, screen } from '@testing-library/react';
import { expect, it, vi } from 'vitest';
import { IntlProvider } from 'react-intl';
import { IntlTestWrapper } from '../i18n/test-utils';
import { ToolActivityDetails } from './ToolActivityDetails';
import chineseMessages from '../i18n/compiled/zh-CN.json';

it('does not invent a known reason for a queued upgrade with an unknown reason code', () => {
  render(
    <ToolActivityDetails
      name="request_model_upgrade"
      action="Adjust analysis depth"
      args={{ target: 'analyze', reason: 'UNKNOWN_REASON', logical_task_id: 'INTERNAL_TASK' }}
      structured={{ status: 'queued', target: 'analyze', routeRevision: 10 }}
      results={[]}
      status="success"
    >
      <span>RAW_DETAILS</span>
    </ToolActivityDetails>,
    { wrapper: IntlTestWrapper }
  );
  expect(screen.getByText('Low')).toBeVisible();
  expect(
    screen.getByText('Requested; waiting for the current operations to finish before handoff.')
  ).toBeVisible();
  expect(screen.queryByText('Reason')).toBeNull();
  expect(screen.queryByText('Further analysis is needed')).toBeNull();
  expect(document.body.textContent).not.toContain('UNKNOWN_REASON');
  expect(document.body.textContent).not.toContain('INTERNAL_TASK');
  expect(screen.queryByText('The tool completed this operation.')).toBeNull();
});

it('presents a queued Refine request without claiming a completed model handoff', () => {
  render(
    <ToolActivityDetails
      name="request_model_upgrade"
      action="Adjust analysis depth"
      args={{ target: 'refine', reason: 'complex_constraints' }}
      structured={{ status: 'queued', target: 'refine', routeRevision: 12 }}
      results={[]}
      status="success"
    >
      <span>RAW_HANDOFF_DETAILS</span>
    </ToolActivityDetails>,
    { wrapper: IntlTestWrapper }
  );
  expect(screen.getByText('Medium')).toBeVisible();
  expect(
    screen.getByText('Requested; waiting for the current operations to finish before handoff.')
  ).toBeVisible();
  expect(screen.queryByText('Switched to Medium')).toBeNull();
  expect(screen.queryByText('The tool completed this operation.')).toBeNull();
  expect(screen.queryByText('RAW_HANDOFF_DETAILS')).toBeNull();
});

it('shows the public handoff plan and keeps internal receipt IDs in technical details', () => {
  render(
    <IntlProvider locale="zh-CN" messages={chineseMessages}>
      <ToolActivityDetails
        name="handoff_execution"
        action="交接执行方案"
        args={{
          target: 'refine',
          plan: {
            source: 'MechGripper.step',
            constraints: ['保留安装孔位置'],
            steps: ['修改限位环'],
            checks: ['复测相交体积'],
            evidence_tool_call_ids: ['INTERNAL_RECEIPT_ID'],
          },
        }}
        structured={{ status: 'queued', target: 'refine' }}
        results={[]}
        status="success"
      >
        <span>INTERNAL_RECEIPT_ID</span>
      </ToolActivityDetails>
    </IntlProvider>
  );
  for (const fact of ['中', 'MechGripper.step', '保留安装孔位置', '修改限位环', '复测相交体积']) {
    expect(screen.getByText(fact)).toBeVisible();
  }
  expect(screen.getByText('已申请，等待当前操作结束后交接。')).toBeVisible();
  expect(screen.queryByText('INTERNAL_RECEIPT_ID')).toBeNull();
});

it('summarizes internal tool-definition loading without showing hashes or schemas', () => {
  render(
    <ToolActivityDetails
      name="load_tool_schemas"
      action="Load"
      args={{ tool_ids: ['hidden'] }}
      results={[
        {
          type: 'text',
          text: JSON.stringify({
            status: 'loaded',
            loaded: [{ id: 'hidden', revision: 'HASH_DO_NOT_SHOW' }],
          }),
        },
      ]}
      structured={undefined}
      status="success"
    >
      <span>RAW_SCHEMA_DO_NOT_SHOW</span>
    </ToolActivityDetails>,
    { wrapper: IntlTestWrapper }
  );
  expect(screen.getByText('Loaded 1 tool definitions.')).toBeVisible();
  expect(screen.queryByText('HASH_DO_NOT_SHOW')).toBeNull();
  expect(screen.queryByText('RAW_SCHEMA_DO_NOT_SHOW')).toBeNull();
});

it.each([
  ['awaiting_confirmation', '等待你决定是否继续'],
  ['monitoring', '正在按你的要求监测资源'],
  ['resume_requested', '已接收恢复请求'],
])('explains resource wait %s using public facts without claiming completion', (state, summary) => {
  render(
    <IntlProvider locale="zh-CN" messages={chineseMessages}>
      <ToolActivityDetails
        name="get_discretization_task"
        action="检查离散化进度"
        args={{}}
        results={[]}
        status="pending"
        structured={{
          task: { status: 'running' },
          resource_wait: {
            state,
            reason: '当前可用内存不足，完整数据已保留。',
            native_child_released: true,
          },
        }}
      >
        {null}
      </ToolActivityDetails>
    </IntlProvider>
  );
  expect(screen.getByText(new RegExp(summary))).toBeVisible();
  expect(screen.getByText('当前可用内存不足，完整数据已保留。')).toBeVisible();
  expect(screen.getByText('已释放建模进程，本次任务设置已保存。')).toBeVisible();
  expect(screen.queryByText('The tool completed this operation.')).not.toBeInTheDocument();
});

it.each([
  [0.002, '0.2%'],
  [6.35e-16, '6.35E-14%'],
] as const)(
  'labels volume errors with their dimensions and retains a nonzero ratio of %s',
  (ratio, percent) => {
    render(
      <IntlProvider locale="zh-CN" messages={chineseMessages}>
        <ToolActivityDetails
          action="生成粒子"
          name="fill_geometry_particles"
          args={{}}
          results={[]}
          status="success"
          structured={{
            discretization: {
              units: 'm',
              native_unit_conversion: {
                from_length: 'mm',
                to_length: 'm',
                length_factor: 0.001,
                area_factor: 1e-6,
                volume_factor: 1e-9,
              },
              validation: {
                source_exact_volume: 1e-9,
                represented_volume: 1e-9,
                volume_absolute_error: 2e-12,
                volume_relative_error: ratio,
              },
            },
          }}
        >
          {null}
        </ToolActivityDetails>
      </IntlProvider>
    );
    expect(screen.queryByText(/体积和绝对体积误差/)).toBeNull();
    expect(screen.queryByText(/1 mm³ =/)).toBeNull();
    expect(screen.getAllByText('1E-9 m³')).toHaveLength(2);
    expect(screen.getByText('2E-12 m³')).toBeVisible();
    expect(screen.getByText(percent)).toBeVisible();
    expect(screen.queryByText('2E-12 mm³')).not.toBeInTheDocument();
  }
);

it('does not label an unknown storage unit as SI or invent a native conversion', () => {
  render(
    <ToolActivityDetails
      action="读取数据"
      name="read"
      args={{}}
      results={[]}
      status="success"
      structured={{
        discretization: { units: 'unknown', validation: { volume_absolute_error: 2e-12 } },
      }}
    >
      {null}
    </ToolActivityDetails>,
    { wrapper: IntlTestWrapper }
  );
  expect(screen.queryByText(/Coordinates and sizes/)).not.toBeInTheDocument();
  expect(screen.queryByText(/Native geometry stays/)).not.toBeInTheDocument();
  expect(screen.queryByText('2E-12 m³')).not.toBeInTheDocument();
});

it('shows useful grid and particle facts while keeping full technical output unmounted until requested', () => {
  const mounted = vi.fn();
  function Technical() {
    mounted();
    return <pre>FULL_NATIVE_DIAGNOSTIC</pre>;
  }
  render(
    <ToolActivityDetails
      action="Generate interior particles"
      name="mpm-solver-api__fill_geometry_particles"
      args={{ source_path: 'C:\\project\\terrain.step' }}
      status="success"
      results={[]}
      structured={{
        summary: 'Interior generation finished.',
        discretization: {
          manifest_path: 'C:\\project\\data\\discretization.json',
          grid: { cell_count: 2400, node_count: 3087 },
          particles: { count: 7564 },
          validation: { volume_relative_error: 0.0024 },
          source: { sha256: 'NOT_PUBLIC_SUMMARY' },
        },
      }}
    >
      <Technical />
    </ToolActivityDetails>,
    { wrapper: IntlTestWrapper }
  );
  expect(screen.getByText('terrain.step')).toBeVisible();
  expect(screen.getByText('2,400')).toBeVisible();
  expect(screen.getByText('7,564')).toBeVisible();
  expect(screen.getByText('0.24%')).toBeVisible();
  expect(screen.getByText('discretization.json')).toBeVisible();
  expect(mounted).not.toHaveBeenCalled();
  expect(screen.queryByText('NOT_PUBLIC_SUMMARY')).not.toBeInTheDocument();
  fireEvent.click(screen.getByRole('button', { name: 'Technical details' }));
  expect(screen.getByText('FULL_NATIVE_DIAGNOSTIC')).toBeVisible();
});

it('shows a readable Chinese failure reason instead of raw JSON or an English traceback', () => {
  render(
    <IntlProvider
      locale="zh-CN"
      messages={{
        'workDetails.result': '结果',
        'workDetails.action': '执行内容',
        'workDetails.technical': '技术详情',
      }}
    >
      <ToolActivityDetails
        action="生成正交网格"
        name="mpm-solver-api__create_cartesian_grid"
        args={{}}
        results={[]}
        status="error"
        structured={{
          error: '实体来源已变化，请重新选择当前模型。',
          traceback: 'Traceback\nPRIVATE_NATIVE_TRACE',
        }}
      >
        <pre>Traceback</pre>
      </ToolActivityDetails>
    </IntlProvider>
  );
  expect(screen.getByText('实体来源已变化，请重新选择当前模型。')).toBeVisible();
  expect(screen.queryByText('Traceback')).not.toBeInTheDocument();
  expect(screen.queryByText('PRIVATE_NATIVE_TRACE')).not.toBeInTheDocument();
});

it('does not describe a queued background task or an interrupted call as a finished result', () => {
  const view = (status: 'success' | 'pending') => (
    <ToolActivityDetails
      action="Run model script"
      name="run_native_geometry"
      args={{}}
      results={[]}
      status={status}
      structured={{ task: { status: 'running' } }}
    >
      {null}
    </ToolActivityDetails>
  );
  const { rerender } = render(view('success'), { wrapper: IntlTestWrapper });
  expect(screen.getByText('The background task has started and is still running.')).toBeVisible();
  rerender(view('pending'));
  expect(screen.getByText('No complete result received.')).toBeVisible();
  expect(screen.queryByText('The tool completed this operation.')).not.toBeInTheDocument();
});

it('keeps CAD execution metadata in the expandable technical details', () => {
  render(
    <IntlProvider locale="zh-CN" messages={chineseMessages}>
      <ToolActivityDetails
        action="建立立方体"
        name="run_native_geometry"
        args={{}}
        results={[]}
        status="success"
        structured={{
          task: {
            status: 'running',
            execution: { mode: 'worker', reason: 'worker_available', available_bytes: 123456 },
          },
        }}
      >
        <pre>FULL_EXECUTION_METADATA</pre>
      </ToolActivityDetails>
    </IntlProvider>
  );
  expect(screen.queryByText(/独立 CAD 进程/)).toBeNull();
  expect(screen.queryByText('123456')).not.toBeInTheDocument();
  expect(screen.queryByText('FULL_EXECUTION_METADATA')).not.toBeInTheDocument();
  fireEvent.click(screen.getByRole('button', { name: '技术详情' }));
  expect(screen.getByText('FULL_EXECUTION_METADATA')).toBeVisible();
});

it.each([
  ['NATIVE_WORKER_MEMORY_LIMIT', 'CAD 任务超出内存上限。请降低所需精度或关闭其他程序后重试。'],
  ['NATIVE_WORKER_CONFLICT', '执行期间模型已被修改。任务结果另存为冲突副本，未覆盖您的编辑。'],
  ['NATIVE_WORKER_CANCELLED', 'CAD 任务已取消。'],
  ['NATIVE_WORKER_CANCELLED_AFTER_COMMIT', '取消请求到达时模型文件已保存。'],
  ['NATIVE_WORKER_CRASH', '独立 CAD 进程意外退出。'],
])('localizes %s in ordinary tool details', (code, expected) => {
  render(
    <IntlProvider locale="zh-CN" messages={chineseMessages}>
      <ToolActivityDetails
        action="建立模型"
        name="run_native_geometry"
        args={{}}
        results={[]}
        status="error"
        structured={{
          task: { status: 'failed', diagnostic: { code }, error: 'RAW_WORKER_FAILURE' },
        }}
      >
        <pre>RAW_WORKER_FAILURE</pre>
      </ToolActivityDetails>
    </IntlProvider>
  );
  expect(screen.getByText(expected)).toBeVisible();
  expect(screen.queryByText('RAW_WORKER_FAILURE')).not.toBeInTheDocument();
});

it('keeps the unsaved-change warning with an unresponsive inline result', () => {
  render(
    <ToolActivityDetails
      action="Change color"
      name="get_geometry_task"
      args={{}}
      results={[]}
      status="error"
      structured={{
        diagnostic: { code: 'NATIVE_INLINE_UNRESPONSIVE' },
        task: { execution: { mode: 'inline', reason: 'gui_required' } },
      }}
    >
      {null}
    </ToolActivityDetails>,
    { wrapper: IntlTestWrapper }
  );
  expect(screen.queryByText('View process (inline)')).toBeNull();
  expect(screen.queryByText('This script uses native view APIs.')).toBeNull();
  expect(screen.getByText('The native view process is not responding.')).toBeVisible();
  expect(
    screen.getByText(/Terminating the native view process may discard unsaved changes/)
  ).toBeVisible();
});

it.each([
  ['invalid_number', 'A numeric value is required.'],
  ['non_finite', 'The value is outside the finite numeric range.'],
  ['invalid_expression', 'The expression is invalid or unsupported.'],
  ['budget_exceeded', 'The expression exceeds the calculation limit.'],
  ['invalid_boolean', 'Boolean operations require explicit comparisons or boolean results.'],
  ['unknown_name', 'Unknown variable or unsuccessful earlier expression.'],
  ['division_by_zero', 'Division by zero.'],
  ['numeric_domain', 'The operation is outside its finite real numeric domain.'],
])(
  'explains numeric %s without losing earlier successful values or exposing raw diagnostics',
  (code, error) => {
    const receipt = {
      ok: false,
      status: 'partial_error',
      results: [
        { name: 'area', expression: 'pi*5**2', value: 78.53981633974483 },
        { name: 'check', expression: 'area<0', value: false },
        {
          name: 'bad',
          expression: 'bad_expression',
          error: { code, message: 'RAW_NUMERIC_DIAGNOSTIC' },
        },
      ],
    };
    render(
      <ToolActivityDetails
        name="evaluate_numeric_expressions"
        action="Check numerical values"
        args={{}}
        structured={receipt}
        results={[]}
        status="error"
      >
        <pre>{JSON.stringify(receipt)}</pre>
      </ToolActivityDetails>,
      { wrapper: IntlTestWrapper }
    );
    expect(
      screen.getByText(
        'Some expressions could not be evaluated. Other returned results are preserved.'
      )
    ).toBeVisible();
    expect(screen.getByText('area: pi*5**2 = 78.53981633974483')).toBeVisible();
    expect(screen.getByText('check: area<0 = False')).toBeVisible();
    expect(screen.getByText(`bad: bad_expression = ${error}`)).toBeVisible();
    expect(document.body.textContent).not.toContain('RAW_NUMERIC_DIAGNOSTIC');
    fireEvent.click(screen.getByRole('button', { name: 'Technical details' }));
    expect(document.body.textContent).toContain('RAW_NUMERIC_DIAGNOSTIC');
  }
);

it('keeps an unknown numeric error and nonfinite/malformed values unconfirmed rather than inventing values', () => {
  const receipt = {
    ok: true,
    status: 'completed',
    results: [
      {
        name: 'unknown',
        expression: 'x+1',
        error: { code: 'NEW_UNKNOWN_CODE', message: 'RAW_UNKNOWN_MESSAGE' },
      },
      { name: 'nonfinite', expression: '1e308*1e308', value: Infinity },
      { name: 'string', expression: 'x<0', value: 'false' },
    ],
  };
  render(
    <ToolActivityDetails
      name="evaluate_numeric_expressions"
      action="Check numerical values"
      args={{}}
      structured={receipt}
      results={[]}
      status="success"
    >
      <pre>{JSON.stringify(receipt)}</pre>
    </ToolActivityDetails>,
    { wrapper: IntlTestWrapper }
  );
  expect(screen.queryByText('Numerical expressions evaluated.')).toBeNull();
  expect(
    screen.getByText(
      'unknown: x+1 = This expression could not be evaluated. See technical details.'
    )
  ).toBeVisible();
  expect(
    screen.getByText('nonfinite: 1e308*1e308 = No complete result received.')
  ).toBeVisible();
  expect(screen.getByText('string: x<0 = No complete result received.')).toBeVisible();
  expect(document.body.textContent).not.toContain('RAW_UNKNOWN_MESSAGE');
  expect(document.body.textContent).not.toContain('NEW_UNKNOWN_CODE');
});

it('does not present an unexpected input value as a returned result while the numeric call is pending', () => {
  render(
    <ToolActivityDetails
      name="evaluate_numeric_expressions"
      action="Check numerical values"
      args={{ expressions: [{ name: 'check', expression: 'x<0', value: false }] }}
      structured={undefined}
      results={[]}
      status="pending"
    >
      {null}
    </ToolActivityDetails>,
    { wrapper: IntlTestWrapper }
  );
  expect(screen.getByText('check: x<0 = No complete result received.')).toBeVisible();
  expect(screen.queryByText('check: x<0 = False')).toBeNull();
  expect(screen.queryByText('Numerical expressions evaluated.')).toBeNull();
});

it('keeps structured image views, line types and uncertainties as source observations without claiming engineering validity', () => {
  const receipt = {
    operation: 'inspect_image',
    status: 'completed',
    source_images: [
      {
        image_id: 'IMAGE_ID_A',
        source_message_id: 'MESSAGE_ID',
        content_hash: 'HASH_A',
        mime_type: 'image/png',
      },
      {
        image_id: 'IMAGE_ID_B',
        source_message_id: 'MESSAGE_ID',
        content_hash: 'HASH_B',
        mime_type: 'image/jpeg',
      },
    ],
    reader: { model_id: 'deepseek-flash', thinking_effort: 'low' },
    literal_observation: {
      views: [
        {
          visible_label: '俯视图',
          outline: '矩形轮廓',
          dimension_annotations: ['长30', '宽40'],
          circles_or_arcs: ['标注D10的圆'],
          hidden_or_center_lines: ['圆心水平与竖直中心线'],
        },
        {
          visible_label: 'FRONT VIEW',
          outline: '矩形轮廓',
          dimension_annotations: ['高50'],
          circles_or_arcs: [],
          hidden_or_center_lines: ['两条竖直虚线'],
        },
      ],
      other_visible_text: ['D10 THRU'],
      uncertainties: ['单位不可辨认。'],
    },
    limitations: 'RAW_FIXED_PROTOCOL',
  };
  render(
    <ToolActivityDetails
      name="inspect_image"
      action="Inspect image"
      args={{ image_ids: ['IMAGE_ID_A', 'IMAGE_ID_B'] }}
      structured={receipt}
      results={[]}
      status="success"
    >
      <pre>{JSON.stringify(receipt)}</pre>
    </ToolActivityDetails>,
    { wrapper: IntlTestWrapper }
  );
  expect(screen.getByText('Image 1 · PNG、Image 2 · JPEG')).toBeVisible();
  expect(screen.getByText('FRONT VIEW')).toBeVisible();
  expect(screen.getAllByTestId('image-view-observation')).toHaveLength(2);
  expect(screen.getAllByTestId('image-view-observation')[1]).toHaveTextContent(
    'Hidden and center lines: 两条竖直虚线'
  );
  expect(screen.getByText('D10 THRU')).toBeVisible();
  expect(screen.getByText('单位不可辨认。')).toBeVisible();
  expect(screen.queryByText(/engineering feasibility/)).toBeNull();
  expect(screen.queryByText('Focus')).toBeNull();
  expect(document.body.textContent).not.toContain('HASH_A');
});

it('labels non-JSON image observations as unstructured and retains their real public text and uncertainties', () => {
  render(
    <ToolActivityDetails
      name="inspect_image"
      action="Inspect image"
      args={{ image_ids: ['OPAQUE'] }}
      structured={{
        operation: 'inspect_image',
        status: 'unstructured_observation',
        literal_observation: {
          public_text: '原图中的部分文字无法分辨。',
          uncertainties: ['未完成结构化核验。'],
        },
      }}
      results={[]}
      status="success"
    >
      {null}
    </ToolActivityDetails>,
    { wrapper: IntlTestWrapper }
  );
  expect(screen.getByText('Observation text')).toBeVisible();
  expect(screen.getByText('原图中的部分文字无法分辨。')).toBeVisible();
  expect(screen.getByText('未完成结构化核验。')).toBeVisible();
  expect(
    screen.queryByText('Visible source information has been read from the original image.')
  ).toBeNull();
  expect(screen.queryByTestId('image-view-observation')).toBeNull();
});

it.each(['cancelled', 'stale', 'failed'])(
  'does not publish late literal observations from an image receipt marked %s',
  (state) => {
    render(
      <ToolActivityDetails
        name="inspect_image"
        action="Inspect image"
        args={{ image_ids: ['OPAQUE'] }}
        structured={{
          operation: 'inspect_image',
          status: state,
          error: { code: state === 'failed' ? 'reader_failed' : state, message: 'RAW_FAILURE' },
          literal_observation: {
            public_text: 'LATE_OBSERVATION_MUST_NOT_RENDER',
            uncertainties: ['LATE_UNCERTAINTY'],
          },
        }}
        results={[]}
        status="error"
      >
        {null}
      </ToolActivityDetails>,
      { wrapper: IntlTestWrapper }
    );
    expect(document.body.textContent).not.toContain('LATE_OBSERVATION_MUST_NOT_RENDER');
    expect(document.body.textContent).not.toContain('LATE_UNCERTAINTY');
    expect(document.body.textContent).not.toContain('RAW_FAILURE');
    expect(screen.queryByTestId('image-view-observation')).toBeNull();
  }
);

it('does not guess successful image observations or error causes from malformed or unknown fields', () => {
  const view = render(
    <ToolActivityDetails
      name="inspect_image"
      action="Inspect image"
      args={{}}
      structured={{
        operation: 'inspect_image',
        status: 'completed',
        literal_observation: {
          views: [{ visible_label: 'BROKEN_VIEW', dimension_annotations: 'NOT_AN_ARRAY' }],
        },
      }}
      results={[]}
      status="success"
    >
      {null}
    </ToolActivityDetails>,
    { wrapper: IntlTestWrapper }
  );
  expect(screen.getByText('No complete result received.')).toBeVisible();
  expect(document.body.textContent).not.toContain('BROKEN_VIEW');
  view.rerender(
    <ToolActivityDetails
      name="inspect_image"
      action="Inspect image"
      args={{}}
      structured={{
        operation: 'inspect_image',
        status: 'failed',
        error: { code: 'NEW_UNKNOWN_CODE', message: 'RAW_UNKNOWN_CAUSE' },
      }}
      results={[]}
      status="error"
    >
      {null}
    </ToolActivityDetails>
  );
  expect(screen.getByText('Image reading did not finish. See technical details.')).toBeVisible();
  expect(document.body.textContent).not.toContain('RAW_UNKNOWN_CAUSE');
});
