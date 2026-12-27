import { act, fireEvent, render, screen, within } from '@testing-library/react';
import { afterEach, beforeEach, expect, it, vi } from 'vitest';
import { WorkflowDecisionCard } from './WorkflowControls';
import type { WorkflowState } from './types';
import type { NativeGeometryState } from '../geometry/types';
import { IntlTestWrapper } from '../i18n/test-utils';

const original = window.electron;
let native: NativeGeometryState;
const answer = vi.fn();
const open = vi.fn();
const continued = vi.fn();
const state = (id = 'geometry-1'): WorkflowState =>
  ({
    pending: {
      id,
      stage: 'geometry',
      subject: 'g1',
      title: '核对几何参数',
      description: '长度 100 mm；宽度 50 mm；高度 20 mm。',
      createdAt: '',
      options: [
        { label: '采用这些参数', description: '', action: 'continue' },
        { label: '修改尺寸', description: '', action: 'revise' },
      ],
    },
  }) as WorkflowState;
const card = (value = state(), directory = '/qa/current') => (
  <WorkflowDecisionCard directory={directory} state={value} busy={false} onContinue={continued} />
);

beforeEach(() => {
  vi.useFakeTimers();
  native = {
    ok: false,
    summary: '原生引擎启动失败',
    engine: { provider: 'native', pid: 0, status: 'error', error: '原生几何路径无效。' },
    task: null,
    document: null,
    references: [],
  };
  answer.mockReset().mockResolvedValue('用户按参数表继续；未核验三维呈现。');
  open.mockReset().mockResolvedValue({ ok: true });
  continued.mockReset();
  Object.assign(window, {
    electron: {
      ...original,
      geometry: { ...original.geometry, state: vi.fn(async () => native), open },
      workflow: { ...original.workflow, answer },
    },
  });
});
afterEach(() => {
  Object.assign(window, { electron: original });
  vi.useRealTimers();
});

it('submits a selected recommendation while the independent native view is still connecting', async () => {
  vi.mocked(window.electron.geometry.state).mockImplementation(() => new Promise(() => {}));
  answer.mockResolvedValue('已采用当前参数');
  render(card(), { wrapper: IntlTestWrapper });
  fireEvent.click(screen.getByRole('radio', { name: /采用这些参数/ }));
  expect(screen.getByRole('button', { name: 'Confirm & continue' })).toBeEnabled();
  await act(async () => {
    fireEvent.click(screen.getByRole('button', { name: 'Confirm & continue' }));
  });
  expect(answer).toHaveBeenCalledExactlyOnceWith('/qa/current', 'geometry-1', 0, '', false);
  expect(continued).toHaveBeenCalledWith('已采用当前参数');
  expect(open).not.toHaveBeenCalled();
});

it('requires explicit parameter-only consent and preserves the parameter table', async () => {
  render(card(), { wrapper: IntlTestWrapper });
  await act(async () => {
    await Promise.resolve();
  });
  expect(screen.getByRole('alert')).toHaveTextContent('原生几何路径无效');
  expect(screen.getByText(/长度 100 mm/)).toBeInTheDocument();
  fireEvent.click(screen.getByRole('radio', { name: /采用这些参数/ }));
  expect(screen.getByRole('button', { name: 'Confirm & continue' })).toBeDisabled();
  fireEvent.click(screen.getByRole('checkbox'));
  await act(async () => {
    fireEvent.click(screen.getByRole('button', { name: 'Confirm & continue' }));
  });
  expect(answer).toHaveBeenCalledExactlyOnceWith('/qa/current', 'geometry-1', 0, '', true);
  expect(continued).toHaveBeenCalledWith(expect.stringContaining('未核验三维呈现'));
});

it('renders calculation approval parameters as a table with separate supporting details', async () => {
  const calculation = state('physics-1');
  calculation.pending = {
    ...calculation.pending!,
    stage: 'physics',
    title: '请确认计算参数',
    description: [
      '| 参数 | 本次采用值 |',
      '|---|---|',
      '| 本构模型 | 线弹性 |',
      '| 网格数 | 4 × 4 × 4 |',
      '{"solver": "solid"}',
      '离散预览（实际初始化规模以求解器为准）：null',
      '校验版本：qa-input',
      '尚未获得本次计算的明确执行意图。确认当前方案后开始；也可以先修改。',
    ].join('\n'),
  };
  render(card(calculation), { wrapper: IntlTestWrapper });

  const table = within(screen.getByRole('table'));
  expect(table.getByRole('columnheader', { name: '本次采用值' })).toBeVisible();
  expect(table.getByRole('cell', { name: '线弹性' })).toBeVisible();
  expect(table.getAllByRole('row')).toHaveLength(3);
  expect(screen.getByText(/确认后开始计算/).closest('table')).toBeNull();
  expect(screen.queryByText(/校验版本|离散预览|\{"solver"/)).not.toBeInTheDocument();

  fireEvent.click(screen.getByRole('radio', { name: /采用这些参数/ }));
  await act(async () => {
    fireEvent.click(screen.getByRole('button', { name: 'Confirm & continue' }));
  });
  expect(answer).toHaveBeenCalledExactlyOnceWith('/qa/current', 'physics-1', 0, '', false);
});

it('retries only the current directory without answering the decision', async () => {
  const view = render(card(), { wrapper: IntlTestWrapper });
  await act(async () => {
    await Promise.resolve();
  });
  await act(async () => {
    fireEvent.click(screen.getByRole('button', { name: 'Retry native view' }));
  });
  expect(open).toHaveBeenCalledExactlyOnceWith('/qa/current', 'native', { restartFailed: true });
  expect(answer).not.toHaveBeenCalled();
  native = {
    ...native,
    ok: true,
    engine: { provider: 'native', pid: 20, status: 'ready', native_window: '500' },
  };
  await act(async () => {
    vi.advanceTimersByTime(550);
    await Promise.resolve();
  });
  expect(screen.queryByRole('checkbox')).not.toBeInTheDocument();
  fireEvent.click(screen.getByRole('radio', { name: /采用这些参数/ }));
  expect(screen.getByRole('button', { name: 'Confirm & continue' })).not.toBeDisabled();
  view.rerender(card(state('geometry-2'), '/qa/other'));
  expect(screen.getByRole('button', { name: 'Confirm & continue' })).toBeDisabled();
});

it('allows revision feedback during failure and never claims parameter-only approval', async () => {
  render(card(), { wrapper: IntlTestWrapper });
  await act(async () => {
    await Promise.resolve();
  });
  fireEvent.click(screen.getByRole('radio', { name: '修改尺寸' }));
  await act(async () => {
    fireEvent.click(screen.getByRole('button', { name: 'Confirm & continue' }));
  });
  expect(answer).toHaveBeenCalledExactlyOnceWith('/qa/current', 'geometry-1', 1, '', false);
});

it('preserves a draft when recommendations are folded and resets only for a new decision', () => {
  const view = render(card(), { wrapper: IntlTestWrapper });
  fireEvent.change(screen.getByRole('textbox'), { target: { value: '长度改成 120 mm' } });
  fireEvent.click(screen.getByRole('button', { name: 'Collapse recommendations' }));
  expect(screen.queryByRole('textbox')).not.toBeInTheDocument();
  fireEvent.click(screen.getByRole('button', { name: 'Expand recommendations' }));
  expect(screen.getByRole('textbox')).toHaveValue('长度改成 120 mm');
  view.rerender(card(state('next-decision')));
  expect(screen.getByRole('textbox')).toHaveValue('');
});

it('offers selectable recommendations only when the assistant has finished explaining', async () => {
  native = { ...native, ok: true, engine: { provider: 'native', pid: 20, status: 'ready' } };
  const view = render(
    <WorkflowDecisionCard directory="/qa/current" state={state()} busy onContinue={continued} />,
    { wrapper: IntlTestWrapper }
  );
  expect(screen.getByRole('status')).toHaveTextContent('Preparing recommendations');
  expect(screen.queryByRole('radio')).not.toBeInTheDocument();
  expect(answer).not.toHaveBeenCalled();
  view.rerender(card());
  fireEvent.click(screen.getByRole('radio', { name: /采用这些参数/ }));
  await act(async () => {
    fireEvent.click(screen.getByRole('button', { name: 'Confirm & continue' }));
  });
  expect(answer).toHaveBeenCalledExactlyOnceWith('/qa/current', 'geometry-1', 0, '', false);
});
