import { render, screen } from '@testing-library/react';
import { describe, expect, it } from 'vitest';
import { IntlTestWrapper } from '../i18n/test-utils';
import { ToolActivityMarker, WorkIcon, toolSymbol } from './ToolActivityMarker';
import { toolActivityDescription } from './toolActivityLabels';
import { createIntl, createIntlCache } from 'react-intl';
import zhMessages from '../i18n/compiled/zh-CN.json';
import { ToolActivityGroup } from './ToolActivityGroup';
import LoadingIndicator from './LoadingIndicator';
import { ChatState } from '../types/chatState';

describe('ToolActivityMarker semantic icon mapping (HUB-053)', () => {
  it('maps Python / script / shell execution tools to the script terminal icon instead of compass', () => {
    for (const tool of [
      'run_project_python',
      'mpm__run_project_python',
      'shell',
      'developer__shell',
      'execute_typescript',
      'run_python',
      'execute_script',
    ]) {
      expect(toolSymbol(tool)).toBe('script');
    }
  });

  it('maps document and report writing tools to the feather write icon, while view stays read', () => {
    for (const tool of [
      'create_file',
      'update_file',
      'docs_tool',
      'write_report',
      'generate_report',
      'write_markdown',
    ]) {
      expect(toolSymbol(tool)).toBe('write');
    }
    expect(toolSymbol('text_editor', { command: 'write' })).toBe('write');
    expect(toolSymbol('text_editor', { command: 'str_replace' })).toBe('write');
    expect(toolSymbol('text_editor', { command: 'view' })).toBe('read');
  });

  it('reserves the compass symbol strictly for CAD geometric drafting tools', () => {
    for (const tool of [
      'create_precision_cad_plate',
      'create_precision_cad_model',
      'move_precision_cad_face',
      'append_precision_cad_feature',
      'run_native_geometry',
    ]) {
      expect(toolSymbol(tool)).toBe('compass');
    }
    expect(toolSymbol('unknown_operation')).toBe('work');
  });

  it('renders distinct SVGs for think (geometric brain), write (feather), script (terminal), compass, and work', () => {
    const names = ['think', 'write', 'script', 'compass', 'work'] as const;
    const markups = names.map((name) => {
      const { container, unmount } = render(<WorkIcon name={name} size={18} />);
      const svg = container.querySelector(`svg[data-work-icon="${name}"]`);
      expect(svg).not.toBeNull();
      const html = svg!.innerHTML;
      unmount();
      return html;
    });
    expect(new Set(markups).size).toBe(names.length);

    // Brain icon uses crisp geometric polyline paths with no filled blob shapes.
    const { container } = render(<WorkIcon name="think" size={18} />);
    const thinkSvg = container.querySelector('svg[data-work-icon="think"]')!;
    expect(thinkSvg.querySelectorAll('path').length).toBeGreaterThanOrEqual(4);
    expect(thinkSvg.querySelector('circle')).toBeNull();
  });

  it('renders the geometric brain icon in LoadingIndicator during ChatState.Thinking', () => {
    const { container } = render(
      <IntlTestWrapper>
        <LoadingIndicator chatState={ChatState.Thinking} />
      </IntlTestWrapper>
    );
    expect(container.querySelector('[data-work-icon="think"]')).toBeVisible();
  });

  it('renders ToolActivityMarker with args-aware symbol resolution', () => {
    const { container, rerender } = render(
      <ToolActivityMarker name="developer__text_editor" args={{ command: 'write' }} status="success" />
    );
    expect(container.querySelector('[data-work-icon="write"]')).toBeInTheDocument();

    rerender(
      <ToolActivityMarker name="developer__text_editor" args={{ command: 'view' }} status="success" />
    );
    expect(container.querySelector('[data-work-icon="read"]')).toBeInTheDocument();

    rerender(<ToolActivityMarker name="mpm__run_project_python" status="loading" />);
    expect(container.querySelector('[data-work-icon="script"]')).toBeInTheDocument();
  });

  it('renders KaTeX math formulas inside the collapsible thinking summary', () => {
    const { container } = render(
      <IntlTestWrapper>
        <ToolActivityGroup
          running
          attachments={null}
          modelActivity={{
            sessionId: 'session-math',
            promptAttemptId: 'attempt-1',
            phase: 'thinking',
            lastEventAt: Date.now(),
            thinkingSummary: {
              current: String.raw`验证有效应力 $\sigma'_{zz} = \sigma_{zz} + \alpha p$ 与 \(\Delta t\)`,
              steps: [String.raw`计算静止土压力系数 $K_0 = 0.5$`],
            },
          }}
        >
          {null}
        </ToolActivityGroup>
      </IntlTestWrapper>
    );
    const summary = screen.getByTestId('thinking-summary');
    expect(summary.querySelectorAll('.katex').length).toBeGreaterThanOrEqual(3);
    expect(container.querySelector('[data-work-icon="think"]')).toBeVisible();
  });
});

describe('ToolActivityMarker upgraded reply-chain icons and web search split (HUB-108)', () => {
  it('renders distinct 32x32 SVGs for think, work, web, find, and solve at both regular (24px) and small (17px) sizes', () => {
    const names = ['think', 'work', 'web', 'find', 'solve'] as const;

    for (const [size, expectedStrokeWidth] of [
      [24, 2],
      [17, 2.27],
    ] as const) {
      const markups = new Map<(typeof names)[number], string>();
      for (const name of names) {
        const { container, unmount } = render(<WorkIcon name={name} size={size} />);
        const svg = container.querySelector(`svg[data-work-icon="${name}"]`);
        expect(svg).not.toBeNull();
        expect(svg?.getAttribute('viewBox')).toBe('0 0 32 32');
        expect(Number(svg?.getAttribute('stroke-width'))).toBe(expectedStrokeWidth);
        markups.set(name, svg!.innerHTML);
        unmount();
      }
      expect(new Set(markups.values()).size).toBe(names.length);
      expect(markups.get('web')).not.toBe(markups.get('find'));
    }

    // Think uses the unified 8-arc dual-lobe path with no circle elements at both sizes.
    const { container: thinkRegular, unmount: unmountThinkRegular } = render(<WorkIcon name="think" size={24} />);
    const thinkRegularSvg = thinkRegular.querySelector('svg[data-work-icon="think"]')!;
    expect(thinkRegularSvg.querySelectorAll('path')).toHaveLength(8);
    expect(thinkRegularSvg.querySelector('circle')).toBeNull();
    const regularThinkMarkup = thinkRegularSvg.innerHTML;
    unmountThinkRegular();

    const { container: thinkSmall } = render(<WorkIcon name="think" size={17} />);
    const thinkSmallSvg = thinkSmall.querySelector('svg[data-work-icon="think"]')!;
    expect(thinkSmallSvg.querySelectorAll('path')).toHaveLength(8);
    expect(thinkSmallSvg.querySelector('circle')).toBeNull();
    expect(thinkSmallSvg.innerHTML).toBe(regularThinkMarkup);
  });

  it('splits web search onto the dedicated web icon while keeping local search as find and fetch_web_page as read', () => {
    for (const tool of ['web_search', 'mpm__web_search', 'search_web', 'custom_web_search', 'search_web_docs']) {
      expect(toolSymbol(tool)).toBe('web');
    }

    for (const tool of ['search', 'tree', 'find_project_conversations', 'search_tools', 'list_precision_cad_documents']) {
      expect(toolSymbol(tool)).toBe('find');
    }

    expect(toolSymbol('fetch_web_page')).toBe('read');

    const { container, rerender } = render(<ToolActivityMarker name="mpm__web_search" status="success" />);
    expect(container.querySelector('svg[data-work-icon="web"]')).toBeInTheDocument();

    rerender(<ToolActivityMarker name="search" status="success" />);
    expect(container.querySelector('svg[data-work-icon="find"]')).toBeInTheDocument();

    rerender(<ToolActivityMarker name="fetch_web_page" status="success" />);
    expect(container.querySelector('svg[data-work-icon="read"]')).toBeInTheDocument();
  });

  it('maps solver execution tools to the pulse-chip solve icon with a chip frame rect and waveform path', () => {
    expect(toolSymbol('submit_solver_job')).toBe('solve');
    expect(toolSymbol('run_simulation')).toBe('solve');

    for (const size of [24, 17]) {
      const { container, unmount } = render(<WorkIcon name="solve" size={size} />);
      const svg = container.querySelector('svg[data-work-icon="solve"]');
      expect(svg).not.toBeNull();
      const rect = svg!.querySelector('rect');
      expect(rect).not.toBeNull();
      expect(rect?.getAttribute('x')).toBe('7.5');
      expect(rect?.getAttribute('y')).toBe('7.5');
      const paths = [...svg!.querySelectorAll('path')].map((p) => p.getAttribute('d') ?? '');
      expect(paths.some((d) => d.includes('L'))).toBe(true);
      unmount();
    }

    const { container } = render(<ToolActivityMarker name="submit_solver_job" status="loading" />);
    const markerSvg = container.querySelector('svg[data-work-icon="solve"]');
    expect(markerSvg).not.toBeNull();
    expect(markerSvg!.querySelector('rect')).not.toBeNull();
    expect([...markerSvg!.querySelectorAll('path')].some((p) => (p.getAttribute('d') ?? '').includes('L'))).toBe(true);
  });

  it('maps native load_skill calls to the read icon (#09) and interface documentation label (HUB-109)', () => {
    expect(toolSymbol('load_skill')).toBe('read');
    expect(toolSymbol('resources__load_skill')).toBe('read');

    const { container } = render(
      <ToolActivityMarker
        name="load_skill"
        args={{ skill: 'particraft-unified', reference: 'unified-solver-inputs.md' }}
        status="success"
      />
    );
    expect(container.querySelector('svg[data-work-icon="read"]')).toBeInTheDocument();

    const zhIntl = createIntl({ locale: 'zh-CN', messages: zhMessages }, createIntlCache());
    expect(
      toolActivityDescription(
        { name: 'load_skill', arguments: { skill: 'particraft-unified', reference: 'unified-solver-inputs.md' } },
        zhIntl
      )
    ).toBe('读取接口说明');
  });
});
