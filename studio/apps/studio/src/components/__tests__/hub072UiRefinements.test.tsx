import fs from 'node:fs';
import path from 'node:path';
import { describe, expect, it, vi } from 'vitest';
import { render, screen, within } from '@testing-library/react';
import { IntlTestWrapper } from '../../i18n/test-utils';
import { ThemeProvider } from '../../contexts/ThemeContext';
import { TooltipProvider } from '../ui/Tooltip';
import MarkdownContent, {
  normalizeCjkEmphasis,
  normalizeListBoundaries,
  normalizeMathDelimiters,
} from '../MarkdownContent';
import { AssistantMessageActions } from '../AssistantMessageActions';
import { InlineEditText } from '../common/InlineEditText';
import { MessageAttachmentCards } from '../MessageAttachmentCards';
import ThemeSelector from '../Sidebar/ThemeSelector';
import ChatSettingsSection from '../settings/chat/ChatSettingsSection';
import SessionActionsHeader from '../SessionActionsHeader';
import { IndependentResultPreview } from '../Simulation/IndependentResultPreview';
import { WorkIcon } from '../ToolActivityMarker';
import { ToolRecordSequence } from '../ToolRecordSequence';
import ToolCallWithResponse from '../ToolCallWithResponse';
import type { Session } from '../../types/session';
import type { ToolRequestMessageContent, ToolResponseMessageContent } from '../../types/message';

vi.mock('../../acp/sessions', () => ({
  acpGetSessionListItem: vi.fn(),
  acpForkSession: vi.fn(),
  acpRenameSession: vi.fn(),
  acpExportSession: vi.fn(),
}));

vi.mock('../settings/mode/ModeSection', () => ({ ModeSection: () => null }));
vi.mock('../settings/security/SecurityToggle', () => ({ SecurityToggle: () => null }));
vi.mock('../settings/response_styles/ResponseStylesSection', () => ({
  ResponseStylesSection: () => null,
}));
vi.mock('../settings/dictation/DictationSettings', () => ({ DictationSettings: () => null }));
vi.mock('../settings/AgentLoopSettings', () => ({ default: () => null }));

const studioSrc = path.resolve(__dirname, '../..');
const workActivityCss = fs.readFileSync(path.join(studioSrc, 'components/workActivity.css'), 'utf8');
const mainCss = fs.readFileSync(path.join(studioSrc, 'styles/main.css'), 'utf8');

describe('HUB-072: 10 Studio UI detail refinements', () => {
  it('1 & 2: aligns work-history prose flush with heading text and omits redundant successful tool labels', () => {
    expect(workActivityCss).toMatch(
      /\.pc-work-history > \[data-work-kind\]\s*\{[^}]*padding-inline-start:\s*var\(--work-indent\)/
    );
    // Tool columns use flex single-line layout rather than a mid-row 52% grid split.
    expect(workActivityCss).not.toContain('min(15em, 52%)');
    expect(workActivityCss).toMatch(/\.pc-work-columns\s*\{[^}]*display:\s*flex/);
    expect(workActivityCss).not.toMatch(/\.pc-work-columns\s*>\s*:last-child\s*\{[^}]*margin-inline-start:\s*auto/);
    const request: ToolRequestMessageContent = {
      type: 'toolRequest',
      id: 'tool-1',
      toolCall: {
        status: 'success',
        value: {
          name: 'mpm__run_project_python',
          arguments: { title: '检查可用的 Agent 模块和公开调用入口' },
        },
      },
    };
    const response: ToolResponseMessageContent = {
      type: 'toolResponse',
      id: 'tool-1',
      toolResult: {
        status: 'success',
        value: { content: [{ type: 'text', text: 'ok' }], isError: false },
      },
    };

    const { container } = render(
      <IntlTestWrapper>
        <ToolCallWithResponse
          toolRequest={request}
          toolResponse={response}
          isCancelledMessage={false}
          isPendingApproval={false}
        />
      </IntlTestWrapper>
    );

    expect(screen.queryByTestId('work-tool-status')).toBeNull();
    const titleSpan = container.querySelector('.pc-work-columns > span.truncate');
    expect(titleSpan).not.toBeNull();
    expect(titleSpan?.className).toContain('whitespace-nowrap');
    expect(titleSpan?.className).toContain('flex-1');

    // Outer wrapper must not clip `.pc-work-tool-trigger`'s `-6px` inline hover capsule margin.
    const singleToolWrapper = container.firstElementChild as HTMLElement | null;
    expect(singleToolWrapper).not.toBeNull();
    expect(singleToolWrapper?.className).toContain('min-w-0');
    expect(singleToolWrapper?.className).not.toContain('overflow-hidden');

    // Grouped successful calls also omit the completion badge.
    const { container: seqContainer } = render(
      <IntlTestWrapper>
        <ToolRecordSequence
          calls={[
            {
              toolRequest: request,
              toolResponse: response,
              isCancelledMessage: false,
              isPendingApproval: false,
            },
            {
              toolRequest: { ...request, id: 'tool-2' },
              toolResponse: { ...response, id: 'tool-2' },
              isCancelledMessage: false,
              isPendingApproval: false,
            },
          ]}
          outcomes={[
            { status: 'success', recovered: false },
            { status: 'success', recovered: false },
          ]}
        />
      </IntlTestWrapper>
    );
    const seqTrigger = seqContainer.querySelector('button.pc-work-tool-trigger');
    expect(seqTrigger).not.toBeNull();
    expect(within(seqTrigger as HTMLElement).queryByTestId('work-tool-status')).toBeNull();
  });

  it('3: renders display math without a gray box background or solid border', () => {
    const katexBlock = mainCss.match(/\.katex-display\s*\{[^}]*\}/)?.[0] ?? '';
    expect(katexBlock).toContain('background-color: transparent');
    expect(katexBlock).toContain('border: 0');
    expect(katexBlock).not.toContain('background-color: var(--color-background-secondary)');
  });

  it('4: uses disc bullet markers and fixes CJK bold, unseparated lists, and LaTeX delimiters while protecting code', () => {
    const ulBlock = mainCss.match(/\.pc-markdown ul\s*\{[^}]*\}/)?.[0] ?? '';
    expect(ulBlock).toContain('list-style-type: disc');
    expect(mainCss).not.toContain("content: '–  '");

    const sample = [
      '这是**“前开后闭”**架构，读取了**UDF接口**，并调用**`SolverFacade`（求解门面）**。',
      '目前没有发现以下接口：',
      '- P2G 粒子到网格映射；',
      '- G2P 网格到粒子映射。',
      '步骤说明：',
      '2. 初始化背景网格',
      '3. 推进隐式时间步',
      '控制方程为 \\(e(t) = F_1 - F_2\\)，积分形式：',
      '\\[v(t) = K_p e(t) + K_i \\int e(t) \\, dt\\]',
      '```markdown',
      '这是**“代码块内保持原样”**',
      '\\[ \\frac{a}{b} \\]',
      '说明行',
      '- 代码块内不插入空行',
      '```',
      '行内代码 `**原样** \\(x+1\\)` 不应改写。',
    ].join('\n');

    const { container } = render(
      <IntlTestWrapper>
        <MarkdownContent content={sample} />
      </IntlTestWrapper>
    );

    const strongTexts = [...container.querySelectorAll('strong')].map((el) => el.textContent);
    expect(strongTexts).toContain('“前开后闭”');
    expect(strongTexts).toContain('UDF接口');
    expect(strongTexts).toContain('SolverFacade（求解门面）');
    expect(container.textContent).not.toContain('\uE000');

    expect(container.querySelectorAll('ul > li')).toHaveLength(2);
    expect(container.querySelectorAll('ol > li')).toHaveLength(2);
    expect(container.querySelectorAll('.katex').length).toBeGreaterThanOrEqual(2);
    expect(container.querySelectorAll('.katex-display').length).toBeGreaterThanOrEqual(1);

    // Code block and inline code remain verbatim.
    const codeBlock = container.querySelector('[data-testid="markdown-code-block"]');
    expect(codeBlock?.textContent).toContain('这是**“代码块内保持原样”**');
    expect(codeBlock?.textContent).toContain('\\[ \\frac{a}{b} \\]');
    expect(normalizeListBoundaries('```md\n说明\n- foo\n```')).toBe('```md\n说明\n- foo\n```');
    expect(normalizeMathDelimiters('`\\(x+1\\)`')).toBe('`\\(x+1\\)`');

    // Edge cases: `$A^{**} + B^{**}$`, link/bare URL with `**(foo)**`, and outer-pipeless GFM tables.
    const inlineMathDual = '双对偶空间 $A^{**} + B^{**}$ 的性质';
    expect(normalizeCjkEmphasis(inlineMathDual)).toBe(inlineMathDual);
    const { container: dualContainer } = render(
      <IntlTestWrapper>
        <MarkdownContent content={inlineMathDual} />
      </IntlTestWrapper>
    );
    expect(dualContainer.textContent).not.toContain('\uE000');
    expect(dualContainer.innerHTML).not.toContain('\uE000');
    expect(dualContainer.querySelector('.katex')).not.toBeNull();

    const globUrl = 'https://example.com/glob/**(foo)**/bar';
    const { container: linkContainer } = render(
      <IntlTestWrapper>
        <MarkdownContent content={`[文档](${globUrl}) ${globUrl}`} />
      </IntlTestWrapper>
    );
    const renderedLinks = [...linkContainer.querySelectorAll('a')];
    expect(renderedLinks).toHaveLength(2);
    for (const a of renderedLinks) {
      expect(a.getAttribute('href')).toBe(globUrl);
      expect(a.getAttribute('href')).not.toContain('%EE%80%80');
    }

    const pipelessTable = 'ColA | ColB\n- | -\n1 | 2';
    expect(normalizeListBoundaries(pipelessTable)).toBe(pipelessTable);
    const { container: tableContainer } = render(
      <IntlTestWrapper>
        <MarkdownContent content={pipelessTable} />
      </IntlTestWrapper>
    );
    expect(tableContainer.querySelector('table')).not.toBeNull();
    expect(tableContainer.querySelectorAll('ul > li')).toHaveLength(0);
  });

  it('5: replaces native HTML title attributes on message actions with theme-adaptive Tooltip triggers', () => {
    expect(mainCss).toContain('.pc-tooltip-content');
    expect(mainCss).toContain('@keyframes pc-tooltip-fade-in');
    expect(mainCss).toContain('@keyframes pc-tooltip-fade-out');

    const { container } = render(
      <IntlTestWrapper>
        <TooltipProvider delayDuration={180} skipDelayDuration={320}>
          <AssistantMessageActions
            sessionId="s1"
            messageId="m1"
            text="Completed answer"
            contentRef={{ current: null }}
            usage={{ inputTokens: 100, outputTokens: 200, totalTokens: 300 }}
            showMetadata
            onRegenerate={vi.fn()}
            iconOnly
          />
        </TooltipProvider>
      </IntlTestWrapper>
    );

    expect(container.querySelectorAll('[title]')).toHaveLength(0);
    const buttons = screen.getAllByRole('button');
    expect(buttons.length).toBeGreaterThanOrEqual(4);
    for (const btn of buttons) {
      expect(btn.getAttribute('aria-label')).toBeTruthy();
      expect(btn.getAttribute('data-tooltip')).toBeTruthy();
    }

    const { container: extraContainer } = render(
      <IntlTestWrapper>
        <TooltipProvider delayDuration={180} skipDelayDuration={320}>
          <div>
            <InlineEditText
              value="会话标题"
              onSave={async () => {}}
              singleClickEdit={false}
              hideNativeTitle
            />
            <InlineEditText value="独立标题" onSave={async () => {}} />
            <MessageAttachmentCards files={[{ path: 'F:/cases/slope.json', name: 'slope.json' }]} />
          </div>
        </TooltipProvider>
      </IntlTestWrapper>
    );
    expect(extraContainer.querySelectorAll('[title]')).toHaveLength(0);
  });

  it('6: renders all 5 theme selector cards in a single 5-column row', () => {
    render(
      <IntlTestWrapper>
        <ThemeProvider>
          <ThemeSelector hideTitle horizontal />
        </ThemeProvider>
      </IntlTestWrapper>
    );

    const grid = screen.getByTestId('theme-card-grid');
    expect(grid.className).toContain('grid-cols-5');
    expect(grid.className).not.toContain('sm:grid-cols-3');
    expect(within(grid).getAllByRole('radio')).toHaveLength(5);
  });

  it('7: removes the Project Hints section from ChatSettingsSection', () => {
    render(
      <IntlTestWrapper>
        <ChatSettingsSection />
      </IntlTestWrapper>
    );

    expect(screen.queryByText(/Project Hints/i)).toBeNull();
    expect(screen.queryByText(/项目提示/)).toBeNull();
    expect(fs.existsSync(path.join(studioSrc, 'components/settings/chat/ProjectHintsSection.tsx'))).toBe(
      false
    );
  });

  it('8: removes the standalone download icon button next to the session title', () => {
    const session = { id: 'sess-1', name: '软件计算功能与二次开发能力', user_set_name: true } as Session;
    render(
      <IntlTestWrapper>
        <SessionActionsHeader session={session} onSessionChange={vi.fn()} />
      </IntlTestWrapper>
    );

    expect(screen.queryByTestId('session-export-markdown-btn')).toBeNull();
    const trigger = screen.getByRole('button', { name: 'Session actions' });
    expect(trigger).not.toHaveAttribute('title');
    expect(trigger).toHaveAttribute('data-tooltip', session.name);
  });

  it('9: removes the open-other-results entry from post-processing empty state', () => {
    const previousPrecisionCad = window.electron.precisionCad;
    window.electron.precisionCad = {
      ...previousPrecisionCad,
      releaseFrames: vi.fn(),
    } as typeof previousPrecisionCad;
    try {
      render(
        <IntlTestWrapper>
          <IndependentResultPreview
            directory="/project"
            sessionId="sess-1"
            series={null}
            onSeries={vi.fn()}
          >
            <div>placeholder</div>
          </IndependentResultPreview>
        </IntlTestWrapper>
      );

      expect(screen.getByTestId('post-process-empty-state')).toBeInTheDocument();
      expect(screen.queryByRole('button', { name: /Open results|打开结果/i })).toBeNull();
    } finally {
      window.electron.precisionCad = previousPrecisionCad;
    }
  });

  it('10: draws the thinking icon on the unified 32x32 dual-lobe geometric brain grid', () => {
    const { container } = render(<WorkIcon name="think" size={16} />);
    const svg = container.querySelector('svg[data-work-icon="think"]');
    expect(svg).not.toBeNull();
    expect(svg?.getAttribute('viewBox')).toBe('0 0 32 32');
    expect(Number(svg?.getAttribute('stroke-width'))).toBe(2.27);
    expect(svg?.querySelectorAll('path')).toHaveLength(8);
    expect(svg?.querySelector('circle')).toBeNull();
  });
});
