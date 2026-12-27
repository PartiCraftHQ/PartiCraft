import { describe, it, expect, vi, beforeEach } from 'vitest';
import { render, screen, fireEvent } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import type { ScheduledJobDto } from '@tianix/agent-client';
import type { ReactNode } from 'react';
import { IntlProvider } from 'react-intl';
import { ScheduleModal } from '../ScheduleModal';
import catalog from '../../../i18n/messages/zh-CN.json';

const messages = Object.fromEntries(
  Object.entries(catalog).map(([id, { defaultMessage }]) => [id, defaultMessage])
);

function ChineseIntlWrapper({ children }: { children: ReactNode }) {
  return (
    <IntlProvider locale="zh-CN" defaultLocale="en" messages={messages}>
      {children}
    </IntlProvider>
  );
}

const base = {
  onClose: vi.fn(),
  onSubmit: vi.fn().mockResolvedValue(undefined),
  isLoadingExternally: false,
  apiErrorExternally: null,
};
const renderModal = (schedule: ScheduledJobDto | null = null) =>
  render(<ScheduleModal {...base} isOpen schedule={schedule} />, { wrapper: ChineseIntlWrapper });
const submit = () =>
  fireEvent.submit(screen.getByRole('button', { name: '创建任务' }).closest('form')!);
const selectScheduleOption = (fieldLabel: string, optionLabel: string) => {
  const combobox = screen.getByLabelText(fieldLabel);
  fireEvent.keyDown(combobox, { key: 'ArrowDown' });
  fireEvent.click(screen.getByRole('option', { name: optionLabel }));
};

describe('natural-language scheduled task form', () => {
  beforeEach(() => vi.clearAllMocks());

  it('replaces the three technical source pickers with intent and an optional name', () => {
    renderModal();
    expect(screen.getByLabelText('名称（可选）')).not.toBeRequired();
    expect(screen.getByLabelText('需求内容')).toBeRequired();
    expect(screen.getByLabelText('计划时间')).toBeInTheDocument();
    expect(
      screen.queryByText(/YAML|Deep link|Saved recipes|Cron expression/i)
    ).not.toBeInTheDocument();
  });

  it('creates a real once-only request without a name and preserves literal requirements', async () => {
    renderModal();
    fireEvent.change(screen.getByLabelText('需求内容'), {
      target: { value: '检查 {{ 面编号 }}，先不要计算。\n整理结果。' },
    });
    fireEvent.change(screen.getByLabelText('计划时间'), { target: { value: '2098-11-06T09:30' } });
    submit();
    expect(base.onSubmit).toHaveBeenCalledWith(
      expect.objectContaining({
        id: expect.stringMatching(/^task-[a-f0-9-]+$/),
        cron: `@once ${new Date('2098-11-06T09:30').toISOString()}`,
        recipe: expect.objectContaining({
          title: '检查 {{ 面编号 }}，先不要计算。',
          prompt: '检查 {{ 面编号 }}，先不要计算。\n整理结果。',
          author: { metadata: 'particraft.plain-scheduled-task/1' },
        }),
      })
    );
  });

  it('accepts a Chinese name independently of the internal schedule identifier', () => {
    renderModal();
    fireEvent.change(screen.getByLabelText('名称（可选）'), {
      target: { value: ' 周末模型检查 ' },
    });
    fireEvent.change(screen.getByLabelText('需求内容'), { target: { value: '整理报告' } });
    submit();
    expect(base.onSubmit.mock.calls[0][0].recipe.title).toBe('周末模型检查');
    expect(base.onSubmit.mock.calls[0][0].id).not.toContain('周末');
  });

  it('rejects missing requirements and past or nonexistent dates without submitting', () => {
    renderModal();
    submit();
    expect(screen.getByRole('alert')).toHaveTextContent('请输入需求内容');
    fireEvent.change(screen.getByLabelText('需求内容'), { target: { value: '检查模型' } });
    fireEvent.change(screen.getByLabelText('计划时间'), { target: { value: '2020-02-29T10:00' } });
    submit();
    expect(screen.getByRole('alert')).toHaveTextContent('未来时间');
    expect(base.onSubmit).not.toHaveBeenCalled();
  });

  it('creates a weekly schedule from regular date controls and no expression field', async () => {
    const user = userEvent.setup();
    renderModal();
    await user.type(screen.getByLabelText('需求内容'), '整理本周结果');
    selectScheduleOption('执行方式', '循环执行');
    selectScheduleOption('重复频率', '每周');
    selectScheduleOption('星期', '星期五');
    fireEvent.change(screen.getByLabelText('执行时间'), { target: { value: '18:25' } });
    submit();
    expect(base.onSubmit.mock.calls[0][0].cron).toBe('0 25 18 * * 5');
    expect(screen.queryByLabelText(/cron/i)).not.toBeInTheDocument();
  });

  it('restores persisted title and requirements and edits the same task', () => {
    const existing = {
      id: 'task-abcdef',
      title: '已有任务',
      prompt: '检查网格',
      cron: '0 30 9 * * *',
    } as ScheduledJobDto;
    renderModal(existing);
    expect(screen.getByLabelText('名称（可选）')).toHaveValue('已有任务');
    expect(screen.getByLabelText('需求内容')).toHaveValue('检查网格');
    fireEvent.change(screen.getByLabelText('需求内容'), {
      target: { value: '检查网格并整理报告' },
    });
    fireEvent.submit(screen.getByRole('button', { name: '保存修改' }).closest('form')!);
    expect(base.onSubmit).toHaveBeenCalledWith(
      expect.objectContaining({
        id: existing.id,
        cron: existing.cron,
        recipe: expect.objectContaining({ prompt: '检查网格并整理报告' }),
      })
    );
  });

  it('clears stale errors and draft data when reopened for another task', () => {
    const { rerender } = renderModal();
    submit();
    expect(screen.getByRole('alert')).toBeInTheDocument();
    rerender(<ScheduleModal {...base} isOpen={false} schedule={null} />);
    rerender(
      <ScheduleModal
        {...base}
        isOpen
        schedule={
          {
            id: 'other',
            title: '另一个任务',
            prompt: '新需求',
            cron: '0 0 8 * * *',
          } as ScheduledJobDto
        }
      />
    );
    expect(screen.queryByRole('alert')).not.toBeInTheDocument();
    expect(screen.getByLabelText('需求内容')).toHaveValue('新需求');
  });

  it('retains an existing advanced recurrence without exposing its syntax or changing it', () => {
    const cron = '0 15 8,18 * * MON-FRI';
    renderModal({ id: 'legacy', title: '旧任务', prompt: '检查结果', cron } as ScheduledJobDto);
    expect(screen.getByLabelText('重复频率')).toHaveAttribute('data-value', 'custom');
    expect(screen.getByLabelText('重复频率')).toHaveTextContent('保留原计划');
    expect(screen.queryByText(cron)).not.toBeInTheDocument();
    fireEvent.submit(screen.getByRole('button', { name: '保存修改' }).closest('form')!);
    expect(base.onSubmit.mock.calls[0][0].cron).toBe(cron);
  });

  it('disables duplicate submission while the server is saving', () => {
    render(<ScheduleModal {...base} isOpen schedule={null} isLoadingExternally />, {
      wrapper: ChineseIntlWrapper,
    });
    expect(screen.getByRole('button', { name: '正在保存…' })).toBeDisabled();
  });

  it('validates only controls in the chosen recurrence and rejects an impossible annual date', async () => {
    renderModal();
    fireEvent.change(screen.getByLabelText('需求内容'), { target: { value: '整理检查清单' } });
    selectScheduleOption('执行方式', '循环执行');
    selectScheduleOption('重复频率', '每年');
    fireEvent.change(screen.getByLabelText('月份'), { target: { value: '2' } });
    fireEvent.change(screen.getByLabelText('日期（日）'), { target: { value: '31' } });
    submit();
    expect(screen.getByRole('alert')).toHaveTextContent('检查循环计划');
    expect(base.onSubmit).not.toHaveBeenCalled();
    selectScheduleOption('重复频率', '每天');
    submit();
    expect(base.onSubmit).toHaveBeenCalledOnce();
  });

  it('keeps legacy seconds when only the requirement is edited', () => {
    renderModal({
      id: 'legacy-seconds',
      title: '旧任务',
      prompt: '检查结果',
      cron: '17 30 9 * * *',
    } as ScheduledJobDto);
    fireEvent.submit(screen.getByRole('button', { name: '保存修改' }).closest('form')!);
    expect(base.onSubmit.mock.calls[0][0].cron).toBe('17 30 9 * * *');
  });

  it('dismisses only the task dialog on Escape', async () => {
    const user = userEvent.setup();
    renderModal();
    await user.click(screen.getByLabelText('需求内容'));
    await user.keyboard('{Escape}');
    expect(base.onClose).toHaveBeenCalledOnce();
    expect(base.onSubmit).not.toHaveBeenCalled();
  });

  it('edits only the time of a legacy task whose content is not exposed to the form', () => {
    renderModal({
      id: 'older-task',
      source: '/config/recipes/older-task.yaml',
      cron: '0 0 9 * * *',
    } as ScheduledJobDto);
    expect(screen.getByText('任务内容沿用原设置')).toBeInTheDocument();
    expect(screen.queryByLabelText('需求内容')).not.toBeInTheDocument();
    expect(screen.queryByLabelText('名称（可选）')).not.toBeInTheDocument();
    expect(screen.queryByText(/yaml|config\/recipes/i)).not.toBeInTheDocument();
    fireEvent.change(screen.getByLabelText('执行时间'), { target: { value: '11:40' } });
    fireEvent.submit(screen.getByRole('button', { name: '保存修改' }).closest('form')!);
    expect(base.onSubmit).toHaveBeenCalledWith({ id: 'older-task', cron: '0 40 11 * * *' });
  });
});
