import { afterEach, describe, it, expect, vi } from 'vitest';
import { fireEvent, render, type RenderOptions } from '@testing-library/react';
import { screen, waitFor, within } from '@testing-library/dom';
import MarkdownContent, {
  normalizeCjkEmphasis,
  normalizeListBoundaries,
  stripDecorativeEmojis,
} from './MarkdownContent';
import { malformedMagnitudeTable, magnitudeTableRows } from './__fixtures__/markdownMagnitudeTable';
import { IntlTestWrapper } from '../i18n/test-utils';
import { ProjectFileSessionContext } from '../projects/ProjectFileContext';
import { consolidateDiscreteLinks, discreteViewLinks } from './discreteViewLinks';
import { acpGetSessionListItem } from '../acp/sessions';

vi.mock('../acp/sessions', () => ({ acpGetSessionListItem: vi.fn() }));
const originalChatImages = window.electron.chatImages;
afterEach(() => {
  window.electron.chatImages = originalChatImages;
});

const renderWithIntl = (ui: React.ReactElement, options?: RenderOptions) =>
  render(ui, { wrapper: IntlTestWrapper, ...options });

// Mock the icons to avoid import issues
vi.mock('./icons', () => ({
  Check: () => <svg data-testid="check-icon" />,
  Copy: () => <svg data-testid="copy-icon" />,
}));

describe('MarkdownContent', () => {
  it('opens a native geometry capture in the conversation image preview', async () => {
    const filePath = '.particraft/geometry/providers/native-4ec90cb5/captures/cad-test-geometry-1.png';
    const directory = 'C:/projects/conversation';
    vi.mocked(acpGetSessionListItem).mockResolvedValueOnce({
      workingDir: directory,
    } as Awaited<ReturnType<typeof acpGetSessionListItem>>);
    const dataUrl = 'data:image/png;base64,dGVzdA==';
    const read = vi.fn().mockResolvedValue({ dataUrl, filePath });
    window.electron.chatImages = { read, menu: vi.fn() };
    renderWithIntl(
      <ProjectFileSessionContext.Provider value="case-session">
        <MarkdownContent content={`[**查看几何预览**](${filePath})`} />
      </ProjectFileSessionContext.Provider>
    );
    expect(read).not.toHaveBeenCalled();
    fireEvent.click(screen.getByRole('link', { name: '查看几何预览' }));
    expect(await screen.findByRole('img', { name: '查看几何预览' })).toHaveAttribute('src', dataUrl);
    expect(read).toHaveBeenCalledWith({ directory, sessionId: 'case-session', filePath });
  });

  it('opens an exact grid link in the owning conversation viewport', () => {
    const listener = vi.fn();
    window.addEventListener('particraft:discrete-view', listener);
    try {
      renderWithIntl(
        <ProjectFileSessionContext.Provider value="case-session">
          <MarkdownContent content="[查看网格](particraft-view:validation-case42:grid)" />
        </ProjectFileSessionContext.Provider>
      );
      const grid = screen.getByRole('link', { name: '查看网格' });
      expect(grid).toHaveClass('!text-[var(--pc-accent)]', 'hover:!underline', 'focus-visible:!underline', 'underline-offset-4');
      expect(grid.className).not.toMatch(/(?:^|\s)(?:bg-|border|rounded)/);
      fireEvent.click(grid);
      expect(listener.mock.calls[0]?.[0].detail).toEqual({
        sessionId: 'case-session',
        identity: 'validation-case42',
        layer: 'grid',
      });
    } finally {
      window.removeEventListener('particraft:discrete-view', listener);
    }
  });
  it('keeps CAD receipts separate from grid and particle links and only opens on click', () => {
    const grid = '[查看网格](particraft-view:validation-A:grid)';
    const particles = '[查看粒子](particraft-view:task-B:particles)';
    const wire = '[查看线框](particraft-view:cad:part-1:2:wireframe)';
    const solid = '[查看实体](particraft-view:cad:solid)';
    const section = '[查看剖切](particraft-view:cad-part-1:section)';
    const invalid = '[过期](particraft-view:cad:part-1:0:section)';
    const receipts = discreteViewLinks({
      type: 'toolResponse', id: 'call',
      toolResult: { status: 'success', value: { structuredContent: {
        ok: true, view_links: { wire, solid, section, invalid }, input_preview: { view_links: [grid, particles] },
      } } },
    });
    const summary = consolidateDiscreteLinks('Done.\n[查看线框](particraft-view:cad:wireframe)', receipts);
    expect(summary).toEqual({ reply: 'Done.', links: [grid, particles, solid, wire, section] });
    const open = vi.fn();
    window.addEventListener('open-simulation-workspace', open);
    try {
      renderWithIntl(
        <ProjectFileSessionContext.Provider value="cad-session">
          <MarkdownContent content={[...summary.links, invalid].join(' · ')} />
        </ProjectFileSessionContext.Provider>
      );
      expect(open).not.toHaveBeenCalled();
      expect(screen.queryByRole('link', { name: '过期' })).toBeNull();
      fireEvent.click(screen.getByRole('link', { name: '查看线框' }));
      fireEvent.click(screen.getByRole('link', { name: '查看剖切' }));
      fireEvent.click(screen.getByRole('link', { name: '查看实体' }));
      expect(open.mock.calls.map(([event]) => event.detail)).toEqual([
        { sessionId: 'cad-session', tab: 'model', cad: { documentId: 'part-1', revision: 2, mode: 'wireframe' } },
        { sessionId: 'cad-session', tab: 'model', cad: { documentId: 'part-1', mode: 'section' } },
        { sessionId: 'cad-session', tab: 'model', cad: { mode: 'solid' } },
      ]);
    } finally {
      window.removeEventListener('open-simulation-workspace', open);
    }
  });

  it('uses product terminology only in opted-in progress prose, including streamed fragments', () => {
    const result = renderWithIntl(
      <MarkdownContent content="我先在精密建模模块中读取内置技能" progressTerminology />
    );
    expect(result.container).toHaveTextContent('我先在精密建模模块中读取接口说明');
    result.rerender(
      <MarkdownContent
        content="我先在精密建模模块中读取内置技能。技能正文已归档，随后建立两个实体。"
        progressTerminology
      />
    );
    expect(result.container).toHaveTextContent('接口说明正文已归档，随后建立两个实体');
    result.rerender(<MarkdownContent content="底层使用精密内核，技能正文如下。" />);
    expect(result.container).toHaveTextContent('底层使用精密内核，技能正文如下');
  });

  it('preserves real identifiers, paths, links, quoted diagnostics and code in progress', () => {
    const source = String.raw`正在读取内置技能并核对几何模型。

文件 C:\接口\技能正文.txt、/opt/内置技能/README.md 和 内置技能说明.md 应保留。

文件 C:\资料\旧资料 内置技能 备份\README.md 和 模型构件.step 应保留。

[CAD 技能正文](https://opencascade.com)

> 诊断: 技能文件不可用

\`particraft_cad.sdk\`

\`\`\`python
from particraft_cad.sdk import Scene
# 技能正文
\`\`\``.replaceAll('\\`', '`');
    const result = renderWithIntl(<MarkdownContent content={source} progressTerminology />);
    expect(result.container).toHaveTextContent('正在读取接口说明并核对几何模型');
    expect(result.container.querySelector('a')).toHaveTextContent('CAD 技能正文');
    expect(result.container.querySelector('a')).toHaveAttribute('href', 'https://opencascade.com');
    expect(result.container.querySelector('blockquote')).toHaveTextContent('诊断: 技能文件不可用');
    expect(result.container).toHaveTextContent(String.raw`C:\接口\技能正文.txt、/opt/内置技能/README.md 和 内置技能说明.md`);
    expect(result.container).toHaveTextContent(String.raw`C:\资料\旧资料 内置技能 备份\README.md 和 模型构件.step`);
    expect(result.container.querySelector('code')).toHaveTextContent('particraft_cad.sdk');
    expect(result.container.querySelector('pre')).toHaveTextContent('from particraft_cad.sdk import Scene');
    expect(source).toContain('正在读取内置技能并核对几何模型');
  });

  it('preserves assistant technical code spans without rewriting literals', () => {
    const result = renderWithIntl(
      <MarkdownContent
        content={'PartiCraft Assistant verified the solid.\n\n`Scene.publish`'}
        assistantTerminology
      />
    );
    expect(result.container).toHaveTextContent('PartiCraft Assistant verified the solid.');
    expect(result.container.querySelector('code')).toHaveTextContent('Scene.publish');
  });

  it('keeps engineering ranges literal while preserving explicit Markdown deletions', () => {
    const { container, rerender } = renderWithIntl(
      <MarkdownContent content="支路 X=0.20~0.30、Y=0.20~0.40，主道 X=0~0.50。" />
    );
    expect(container.querySelector('del')).toBeNull();
    expect(container).toHaveTextContent('X=0.20~0.30、Y=0.20~0.40');
    rerender(<MarkdownContent content="支路 X=0.20~0.30、Y=0.20~0.40。~~旧尺寸~~" />);
    expect(container.querySelectorAll('del')).toHaveLength(1);
    expect(container.querySelector('del')).toHaveTextContent('旧尺寸');
  });

  it.each([
    [String.raw`![自然预览](F:\项目\.local\reports\_预览.png)`, 'F:/项目/.local/reports/_预览.png'],
    [
      String.raw`![自然预览](<F:\项目\.local\reports\带 空格(1).png> "说明")`,
      'F:/项目/.local/reports/带 空格(1).png',
    ],
    [
      String.raw`[![自然预览](F:\项目\.local\reports\_预览.png)](https://example.com)`,
      'F:/项目/.local/reports/_预览.png',
    ],
    [
      String.raw`![自然预览][preview]` +
        '\n\n' +
        String.raw`[preview]: F:\项目\.local\reports\_预览.png "说明"`,
      'F:/项目/.local/reports/_预览.png',
    ],
  ])(
    'recovers a Windows image destination from its Markdown source: %s',
    async (content, filePath) => {
      const read = vi.fn().mockResolvedValue({ dataUrl: 'data:image/png;base64,dGVzdA==' });
      window.electron.chatImages = { read, menu: vi.fn() };
      vi.mocked(acpGetSessionListItem).mockResolvedValue({
        workingDir: 'F:/项目/.local',
      } as Awaited<ReturnType<typeof acpGetSessionListItem>>);
      renderWithIntl(
        <ProjectFileSessionContext.Provider value="session-windows">
          <MarkdownContent content={content} />
        </ProjectFileSessionContext.Provider>
      );
      expect(await screen.findByRole('img', { name: '自然预览' })).toHaveAttribute(
        'src',
        'data:image/png;base64,dGVzdA=='
      );
      expect(read).toHaveBeenCalledWith({
        directory: 'F:/项目/.local',
        sessionId: 'session-windows',
        filePath,
      });
    }
  );

  it.each([
    String.raw`[模型](F:\项目\.local\models\_模型(1).step "原生模型")`,
    String.raw`[模型][model]` + '\n\n' + String.raw`[model]: F:\项目\.local\models\_模型(1).step`,
  ])(
    'recovers Windows link destinations through existing conversation authorization: %s',
    async (content) => {
      const revealFile = vi.fn().mockResolvedValue(undefined);
      window.electron.projects = { ...window.electron.projects, revealFile };
      vi.mocked(acpGetSessionListItem).mockResolvedValue({
        workingDir: 'F:/项目/.local',
      } as Awaited<ReturnType<typeof acpGetSessionListItem>>);
      renderWithIntl(
        <ProjectFileSessionContext.Provider value="session-windows">
          <MarkdownContent content={content} />
        </ProjectFileSessionContext.Provider>
      );
      fireEvent.click(await screen.findByRole('link', { name: '模型' }));
      await waitFor(() =>
        expect(revealFile).toHaveBeenCalledWith(
          'F:/项目/.local',
          'session-windows',
          'F:/项目/.local/models/_模型(1).step'
        )
      );
    }
  );

  it.each([
    '`' + String.raw`![示例](F:\项目\.local\reports\预览.png)` + '`',
    '```md\n' + String.raw`![示例](F:\项目\.local\reports\预览.png)` + '\n```',
  ])('keeps Windows image examples in code literal: %s', (content) => {
    const read = vi.fn();
    window.electron.chatImages = { read, menu: vi.fn() };
    renderWithIntl(
      <ProjectFileSessionContext.Provider value="session-windows">
        <MarkdownContent content={content} />
      </ProjectFileSessionContext.Provider>
    );
    expect(screen.queryByRole('img')).not.toBeInTheDocument();
    expect(read).not.toHaveBeenCalled();
  });

  it('retains main-process authorization for recovered Windows images', async () => {
    const read = vi.fn().mockRejectedValue(new Error('not authorized'));
    window.electron.chatImages = { read, menu: vi.fn() };
    vi.mocked(acpGetSessionListItem).mockResolvedValue({ workingDir: 'D:/当前对话' } as Awaited<
      ReturnType<typeof acpGetSessionListItem>
    >);
    renderWithIntl(
      <ProjectFileSessionContext.Provider value="session-windows">
        <MarkdownContent content={String.raw`![其他图片](F:\其他项目\.local\reports\预览.png)`} />
      </ProjectFileSessionContext.Provider>
    );
    expect(await screen.findByRole('status')).toHaveTextContent('Unable to load image');
    expect(read).toHaveBeenCalledWith({
      directory: 'D:/当前对话',
      sessionId: 'session-windows',
      filePath: 'F:/其他项目/.local/reports/预览.png',
    });
  });

  it('does not guess a missing separator without an original Windows destination', async () => {
    const read = vi.fn().mockRejectedValue(new Error('missing'));
    window.electron.chatImages = { read, menu: vi.fn() };
    vi.mocked(acpGetSessionListItem).mockResolvedValue({ workingDir: 'F:/项目/.local' } as Awaited<
      ReturnType<typeof acpGetSessionListItem>
    >);
    renderWithIntl(
      <ProjectFileSessionContext.Provider value="session-windows">
        <MarkdownContent content="![预览](F:/项目.local/reports/预览.png)" />
      </ProjectFileSessionContext.Provider>
    );
    await screen.findByRole('status');
    expect(read).toHaveBeenCalledWith({
      directory: 'F:/项目/.local',
      sessionId: 'session-windows',
      filePath: 'F:/项目.local/reports/预览.png',
    });
  });

  it.each([
    '<img src="reports/安装底板完整预览.png" alt="安装底板完整预览" width="560" />',
    '<IMG SRC="/reports/安装底板完整预览.png" ALT="安装底板完整预览" HEIGHT="400">',
    "预览：<img src='reports/安装底板完整预览.png' alt='安装底板完整预览' />",
  ])(
    'renders a single HTML image through the authorized conversation preview: %s',
    async (content) => {
      const read = vi.fn().mockResolvedValue({ dataUrl: 'data:image/png;base64,dGVzdA==' });
      window.electron.chatImages = { read, menu: vi.fn() };
      vi.mocked(acpGetSessionListItem).mockResolvedValue({
        workingDir: 'D:/项目/当前对话',
      } as Awaited<ReturnType<typeof acpGetSessionListItem>>);
      renderWithIntl(
        <ProjectFileSessionContext.Provider value="session-preview">
          <MarkdownContent content={content} />
        </ProjectFileSessionContext.Provider>
      );
      const image = await screen.findByRole('img', { name: '安装底板完整预览' });
      expect(image).toHaveAttribute('src', 'data:image/png;base64,dGVzdA==');
      expect(image.closest('button')).toHaveClass('w-1/2');
      expect(read).toHaveBeenCalledWith({
        directory: 'D:/项目/当前对话',
        sessionId: 'session-preview',
        filePath: 'reports/安装底板完整预览.png',
      });
    }
  );

  it.each([
    '`<img src="reports/example.png" />`',
    '```html\n<img src="reports/example.png" />\n```',
    '~~~html\n<img src="reports/example.png" />\n~~~',
  ])('keeps HTML image examples inside code as literal text: %s', (content) => {
    const read = vi.fn();
    window.electron.chatImages = { read, menu: vi.fn() };
    const { container } = renderWithIntl(<MarkdownContent content={content} />);
    expect(container).toHaveTextContent('<img src="reports/example.png" />');
    expect(screen.queryByRole('img')).not.toBeInTheDocument();
    expect(read).not.toHaveBeenCalled();
  });

  it.each([
    '<img src="reports/example.png" onerror="alert(1)" />',
    '<img src="reports/example.png" style="position:fixed" />',
    '<img src="reports/example.png" srcset="https://example.com/other.png 2x" />',
    '<img src="reports/example.png" /><script>alert(1)</script>',
    '<div><img src="reports/example.png" /></div>',
    '<img src="reports/one.png" /><img src="reports/two.png" />',
    '<img src="javascript:alert(1)" />',
    '<img src="java&#x73;cript:alert(1)" />',
    '<img src="data:image/svg+xml,unsafe" />',
  ])('does not enable raw HTML or image event/layout attributes: %s', (content) => {
    const read = vi.fn();
    window.electron.chatImages = { read, menu: vi.fn() };
    const { container } = renderWithIntl(<MarkdownContent content={content} />);
    expect(container.querySelector('img, script, iframe, [onerror], [srcset]')).toBeNull();
    expect(read).not.toHaveBeenCalled();
  });

  it('decodes image attribute entities without interpreting them as HTML', async () => {
    const read = vi.fn().mockResolvedValue({ dataUrl: 'data:image/png;base64,dGVzdA==' });
    window.electron.chatImages = { read, menu: vi.fn() };
    vi.mocked(acpGetSessionListItem).mockResolvedValue({
      workingDir: 'D:/项目/当前对话',
    } as Awaited<ReturnType<typeof acpGetSessionListItem>>);
    renderWithIntl(
      <ProjectFileSessionContext.Provider value="session-preview">
        <MarkdownContent
          content={'<img src="reports/孔&amp;槽.png" alt="孔 &amp; &lt;槽&gt;" />'}
        />
      </ProjectFileSessionContext.Provider>
    );
    expect(await screen.findByRole('img', { name: '孔 & <槽>' })).toBeInTheDocument();
    expect(read).toHaveBeenCalledWith({
      directory: 'D:/项目/当前对话',
      sessionId: 'session-preview',
      filePath: 'reports/孔&槽.png',
    });
  });

  it('continues suppressing HTML images in diagnostic messages', () => {
    const read = vi.fn();
    window.electron.chatImages = { read, menu: vi.fn() };
    renderWithIntl(
      <MarkdownContent
        content={'正在检查。\n\n<img src="reports/example.png" />'}
        showImages={false}
      />
    );
    expect(screen.getByText('正在检查。')).toBeInTheDocument();
    expect(screen.queryByRole('img')).not.toBeInTheDocument();
    expect(read).not.toHaveBeenCalled();
  });

  it('keeps HTML local images subject to main-process authorization', async () => {
    const read = vi.fn().mockRejectedValue(new Error('not authorized'));
    window.electron.chatImages = { read, menu: vi.fn() };
    vi.mocked(acpGetSessionListItem).mockResolvedValue({
      workingDir: 'D:/项目/当前对话',
    } as Awaited<ReturnType<typeof acpGetSessionListItem>>);
    renderWithIntl(
      <ProjectFileSessionContext.Provider value="session-preview">
        <MarkdownContent content={'<img src="F:/其他项目/reports/example.png" />'} />
      </ProjectFileSessionContext.Provider>
    );
    expect(await screen.findByRole('status')).toHaveTextContent('Unable to load image');
    expect(screen.queryByRole('img')).not.toBeInTheDocument();
    expect(read).toHaveBeenCalledWith({
      directory: 'D:/项目/当前对话',
      sessionId: 'session-preview',
      filePath: 'F:/其他项目/reports/example.png',
    });
  });

  it('reveals historical report paths in their own conversation without exposing the absolute path', async () => {
    const revealFile = vi.fn().mockResolvedValue(undefined);
    window.electron.projects = { ...window.electron.projects, revealFile };
    vi.mocked(acpGetSessionListItem).mockResolvedValue({ workingDir: 'D:/项目/对话甲' } as Awaited<
      ReturnType<typeof acpGetSessionListItem>
    >);
    renderWithIntl(
      <ProjectFileSessionContext.Provider value="session-a">
        <MarkdownContent content={'完整参数表见：`reports/模型参数表.md`'} />
      </ProjectFileSessionContext.Provider>
    );
    const link = await screen.findByRole('link', { name: '模型参数表.md' });
    fireEvent.click(link);
    await waitFor(() =>
      expect(revealFile).toHaveBeenCalledWith(
        'D:/项目/对话甲',
        'session-a',
        'reports/模型参数表.md'
      )
    );
    expect(link.textContent).not.toContain('reports/');
  });

  it('keeps descriptive Markdown labels and never opens a project file as an external URL', async () => {
    const revealFile = vi.fn().mockResolvedValue(undefined);
    window.electron.projects = { ...window.electron.projects, revealFile };
    vi.mocked(acpGetSessionListItem).mockResolvedValue({ workingDir: 'D:/项目/对话乙' } as Awaited<
      ReturnType<typeof acpGetSessionListItem>
    >);
    renderWithIntl(
      <ProjectFileSessionContext.Provider value="session-b">
        <MarkdownContent content={'[完整参数表](reports/模型参数表.md)'} />
      </ProjectFileSessionContext.Provider>
    );
    fireEvent.click(await screen.findByRole('link', { name: '完整参数表' }));
    await waitFor(() =>
      expect(revealFile).toHaveBeenCalledWith(
        'D:/项目/对话乙',
        'session-b',
        'reports/模型参数表.md'
      )
    );
  });

  describe('HTML Security Integration', () => {
    it('renders safe markdown content normally', async () => {
      const content = `# Test Title

Visit <https://example.com> for more info.

Contact <admin@example.com> for support.

Use \`Array<T>\` for generics.`;

      renderWithIntl(<MarkdownContent content={content} />);

      await waitFor(() => {
        expect(screen.getByText('Test Title')).toBeInTheDocument();
        expect(screen.getByText(/Visit/)).toBeInTheDocument();
        expect(screen.getByText(/for more info/)).toBeInTheDocument();
        expect(screen.getByText(/Contact/)).toBeInTheDocument();
        expect(screen.getByText(/for support/)).toBeInTheDocument();
      });

      // Should not create extra code blocks for safe content
      const codeBlocks = screen.queryAllByText(/```html/);
      expect(codeBlocks).toHaveLength(0);
    });

    it('wraps dangerous HTML in code blocks', async () => {
      const content = `# Security Test

This is safe text.

<script>alert('xss')</script>

More safe text.`;

      renderWithIntl(<MarkdownContent content={content} />);

      await waitFor(() => {
        expect(screen.getByText('Security Test')).toBeInTheDocument();
        expect(screen.getByText('This is safe text.')).toBeInTheDocument();
        expect(screen.getByText('More safe text.')).toBeInTheDocument();
      });

      // The script tag should be in a code block, not executed
      const scriptElements = document.querySelectorAll('script');
      expect(scriptElements).toHaveLength(0); // No actual script tags should be created

      // Should find the script content in a code block (text may be split across spans)
      await waitFor(() => {
        expect(screen.getByText(/alert/)).toBeInTheDocument();
        expect(screen.getByText(/xss/)).toBeInTheDocument();
      });
    });

    it('handles HTML comments securely', async () => {
      const content = `# Comment Test

<!-- This is a malicious comment -->

Normal text continues.`;

      renderWithIntl(<MarkdownContent content={content} />);

      await waitFor(() => {
        expect(screen.getByText('Comment Test')).toBeInTheDocument();
        expect(screen.getByText('Normal text continues.')).toBeInTheDocument();
      });

      // Comment should be in a code block
      await waitFor(() => {
        expect(screen.getByText(/This is a malicious comment/)).toBeInTheDocument();
      });
    });

    it('preserves existing code blocks', async () => {
      const content = `# Code Block Test

\`\`\`javascript
const html = "<div>This is safe in a code block</div>";
console.log(html);
\`\`\`

<div>This should be wrapped</div>`;

      renderWithIntl(<MarkdownContent content={content} />);

      await waitFor(() => {
        expect(screen.getByText('Code Block Test')).toBeInTheDocument();
      });

      // Should preserve the original JavaScript code block (text may be split)
      await waitFor(() => {
        expect(screen.getByText(/const/)).toBeInTheDocument();
        const codeElements = document.querySelectorAll('code');
        expect(within(codeElements[0] as HTMLElement).getAllByText(/html/)).toHaveLength(2); // Variable name and function parameter
      });

      // The div outside the code block should be wrapped
      await waitFor(() => {
        expect(screen.getByText(/This should be wrapped/)).toBeInTheDocument();
      });
    });

    it('handles mixed safe and unsafe content', async () => {
      const content = `# Mixed Content Test

1. Auto-link: <https://block.dev>
2. Inline code: \`const x = Array<T>();\`
3. Real markup: <input type="text" disabled>
4. Placeholder path: <project-root>/src`;

      renderWithIntl(<MarkdownContent content={content} />);

      await waitFor(() => {
        expect(screen.getByText('Mixed Content Test')).toBeInTheDocument();
        expect(screen.getByText(/Auto-link/)).toBeInTheDocument();
        expect(screen.getByText(/Inline code/)).toBeInTheDocument();
        expect(screen.getByText(/Real markup/)).toBeInTheDocument();
        expect(screen.getByText(/Placeholder path/)).toBeInTheDocument();
      });

      // Only the input tag should be wrapped
      await waitFor(() => {
        expect(screen.getByText(/input/)).toBeInTheDocument();
        expect(screen.getByText(/type/)).toBeInTheDocument();
        expect(screen.getByText(/disabled/)).toBeInTheDocument();
      });

      // Should not have actual input elements in the DOM
      const inputElements = document.querySelectorAll('input');
      expect(inputElements).toHaveLength(0);
    });
  });

  describe('Code Block Functionality', () => {
    it('renders code blocks with syntax highlighting', async () => {
      const content = `\`\`\`javascript
console.log('Hello, World!');
\`\`\``;

      renderWithIntl(<MarkdownContent content={content} />);

      await waitFor(() => {
        expect(screen.getByText(/console/)).toBeInTheDocument();
        expect(screen.getByText(/log/)).toBeInTheDocument();
        expect(screen.getByText(/Hello, World!/)).toBeInTheDocument();
      });
    });

    it('renders inline code', async () => {
      const content = 'Use `console.log()` to debug.';

      renderWithIntl(<MarkdownContent content={content} />);

      await waitFor(() => {
        expect(screen.getByText(/Use/)).toBeInTheDocument();
        expect(screen.getByText(/to debug/)).toBeInTheDocument();
        expect(screen.getByText('console.log()')).toBeInTheDocument();
      });
    });

    it.each(['```\n```', '```text\n   \n```', '```'])(
      'does not render an empty fenced panel after user prose (%s)',
      (fence) => {
        const { container } = renderWithIntl(
          <MarkdownContent content={`只建立模型，保存后停止。\n\n${fence}`} />
        );
        expect(screen.getByText('只建立模型，保存后停止。')).toBeInTheDocument();
        expect(container.querySelector('pre')).not.toBeInTheDocument();
        expect(screen.queryByRole('button', { name: 'Copy code' })).not.toBeInTheDocument();
      }
    );

    it('renders untagged fenced code blocks (no language) through the same CodeBlock component as tagged blocks', async () => {
      const plainTextBlock = [
        'first line of plain text',
        'second line of plain text',
        '',
        'line after a blank line',
      ].join('\n');
      const content = ['```', plainTextBlock, '```'].join('\n');

      const { container } = renderWithIntl(<MarkdownContent content={content} />);

      await waitFor(() => {
        expect(screen.getByText(/first line of plain text/)).toBeInTheDocument();
      });

      // There should be exactly one <pre> element wrapping exactly one <code>
      // element that contains the entire multi-line block as a single node,
      // rather than one <code>/<pre> pairing per line.
      const preElements = container.querySelectorAll('pre');
      expect(preElements).toHaveLength(1);

      const codeElementsInsidePre = preElements[0].querySelectorAll('code');
      expect(codeElementsInsidePre).toHaveLength(1);
      expect(codeElementsInsidePre[0].textContent).toContain('first line of plain text');
      expect(codeElementsInsidePre[0].textContent).toContain('line after a blank line');

      // The block should NOT use the small single-line "inline code" badge
      // style - that would indicate the bug regressed.
      expect(codeElementsInsidePre[0].className).not.toContain('bg-inline-code');

      // It should get the same hover "copy" button that tagged code blocks
      // get, since it now renders through the shared CodeBlock component.
      expect(preElements[0].querySelector('[data-testid="copy-icon"]')).toBeInTheDocument();
    });
  });

  describe('Markdown Features', () => {
    it('renders headers correctly', async () => {
      const content = `# H1 Header
## H2 Header
### H3 Header`;

      renderWithIntl(<MarkdownContent content={content} />);

      await waitFor(() => {
        expect(screen.getByRole('heading', { level: 1, name: 'H1 Header' })).toBeInTheDocument();
        expect(screen.getByRole('heading', { level: 2, name: 'H2 Header' })).toBeInTheDocument();
        expect(screen.getByRole('heading', { level: 3, name: 'H3 Header' })).toBeInTheDocument();
      });
    });

    it('renders lists correctly', async () => {
      const content = `- Item 1
- Item 2
- Item 3

1. Numbered 1
2. Numbered 2`;

      renderWithIntl(<MarkdownContent content={content} />);

      await waitFor(() => {
        expect(screen.getByText('Item 1')).toBeInTheDocument();
        expect(screen.getByText('Item 2')).toBeInTheDocument();
        expect(screen.getByText('Item 3')).toBeInTheDocument();
        expect(screen.getByText('Numbered 1')).toBeInTheDocument();
        expect(screen.getByText('Numbered 2')).toBeInTheDocument();
      });
    });

    it('renders links with correct attributes', async () => {
      const content = '[Visit Block](https://block.dev)';

      renderWithIntl(<MarkdownContent content={content} />);

      await waitFor(() => {
        const link = screen.getByRole('link', { name: 'Visit Block' });
        expect(link).toBeInTheDocument();
        expect(link).toHaveAttribute('href', 'https://block.dev');
        expect(link).toHaveAttribute('target', '_blank');
        expect(link).toHaveAttribute('rel', 'noopener noreferrer');
      });
    });

    it('delegates unknown protocol confirmation to the main process once', async () => {
      const openExternal = vi.fn().mockResolvedValue('cancelled');
      window.electron.openExternal = openExternal;
      renderWithIntl(<MarkdownContent content="[Open app](custom-handler:resource)" />);

      fireEvent.click(await screen.findByRole('link', { name: 'Open app' }));

      await waitFor(() => {
        expect(openExternal).toHaveBeenCalledOnce();
        expect(openExternal).toHaveBeenCalledWith('custom-handler:resource');
      });
      expect(screen.queryByRole('dialog')).not.toBeInTheDocument();
    });

    it('renders type-specific aria-hidden SVG icons for files, discrete views, jobs, and URLs without altering link text', async () => {
      const content = [
        '- [solver.py](scripts/solver.py)',
        '- [common.rs · L56–177](F:/repo/src/common.rs)',
        '- [App.tsx](F:/repo/src/App.tsx)',
        '- [useCudaSetup.ts](F:/repo/src/useCudaSetup.ts)',
        '- [bracket.step](models/bracket.step)',
        '- [stress.vtu](results/stress.vtu)',
        '- [查看网格](particraft-view:validation-case1:grid)',
        '- [查看粒子](particraft-view:task-case2:particles)',
        '- [任务回执](tianix-job:mpm:job-42ab)',
        '- [Docs](https://example.com/guide)',
      ].join('\n');

      renderWithIntl(
        <ProjectFileSessionContext.Provider value="session-icons">
          <MarkdownContent content={content} />
        </ProjectFileSessionContext.Provider>
      );

      const expected: Array<[string, string]> = [
        ['solver.py', 'python'],
        ['common.rs · L56–177', 'rust'],
        ['App.tsx', 'react'],
        ['useCudaSetup.ts', 'typescript'],
        ['bracket.step', 'cad'],
        ['stress.vtu', 'simulation'],
        ['查看网格', 'discrete-grid'],
        ['查看粒子', 'discrete-particles'],
        ['任务回执', 'job'],
        ['Docs', 'external'],
      ];

      for (const [label, kind] of expected) {
        const link = await screen.findByRole('link', { name: label });
        expect(link.textContent).toBe(label);
        const icon = link.querySelector('svg[aria-hidden="true"]');
        expect(icon).toHaveAttribute('data-link-kind', kind);
      }
    });

    it('does not attach a link icon to image-only Markdown links or blocked URLs', async () => {
      window.electron.chatImages = {
        read: vi.fn().mockResolvedValue({ dataUrl: 'data:image/png;base64,dGVzdA==' }),
        menu: vi.fn(),
      };
      vi.mocked(acpGetSessionListItem).mockResolvedValue({
        workingDir: 'F:/项目/.local',
      } as Awaited<ReturnType<typeof acpGetSessionListItem>>);

      const { container } = renderWithIntl(
        <ProjectFileSessionContext.Provider value="session-img-link">
          <MarkdownContent
            content={'[![预览图](reports/preview.png)](https://example.com)\n\n[Unsafe](javascript:alert(1))'}
          />
        </ProjectFileSessionContext.Provider>
      );

      expect(await screen.findByRole('img', { name: '预览图' })).toBeInTheDocument();
      const imageLink = container.querySelector('a[href="https://example.com"]');
      expect(imageLink?.querySelector('[data-link-kind]')).toBeNull();
      const blockedLink = screen.getByText('Unsafe').closest('a');
      expect(blockedLink?.querySelector('[data-link-kind]')).toBeNull();
    });

    it('renders a language header icon alongside the copy button in fenced code blocks', async () => {
      const { container } = renderWithIntl(
        <MarkdownContent content={'```python\nprint("particraft")\n```'} />
      );

      await waitFor(() => {
        const pre = container.querySelector('pre');
        expect(pre).toBeInTheDocument();
        expect(pre?.querySelector('svg[data-link-kind="python"][aria-hidden="true"]')).toBeInTheDocument();
        expect(pre?.querySelector('[data-testid="copy-icon"]')).toBeInTheDocument();
      });
    });

    it('renders tables correctly', async () => {
      const content = `| Name | Value |
|------|-------|
| Test | 123   |
| Demo | 456   |`;

      renderWithIntl(<MarkdownContent content={content} />);

      await waitFor(() => {
        expect(screen.getByText('Name')).toBeInTheDocument();
        expect(screen.getByText('Value')).toBeInTheDocument();
        expect(screen.getByText('Test')).toBeInTheDocument();
        expect(screen.getByText('123')).toBeInTheDocument();
        expect(screen.getByText('Demo')).toBeInTheDocument();
        expect(screen.getByText('456')).toBeInTheDocument();
      });
    });
  });

  describe('Error Handling', () => {
    it('handles empty content gracefully', async () => {
      renderWithIntl(<MarkdownContent content="" />);

      // Should not throw and should render the component
      const container = document.querySelector('.w-full.overflow-x-hidden');
      expect(container).toBeInTheDocument();
    });

    it('handles malformed markdown gracefully', async () => {
      const content = `# Unclosed header
[Unclosed link(https://example.com
\`\`\`
Unclosed code block`;

      renderWithIntl(<MarkdownContent content={content} />);

      await waitFor(() => {
        // Should still render what it can
        expect(screen.getByText('Unclosed header')).toBeInTheDocument();
      });
    });
  });

  describe('Line Break Functionality', () => {
    it('preserves single line breaks with remark-breaks plugin', async () => {
      const content = `First line
Second line
Third line`;

      const { container } = renderWithIntl(<MarkdownContent content={content} />);

      await waitFor(() => {
        // Check that all text content is present (text may be split by <br> tags)
        expect(container).toHaveTextContent('First line');
        expect(container).toHaveTextContent('Second line');
        expect(container).toHaveTextContent('Third line');
      });

      // Check that line breaks are preserved (rendered as <br> tags)
      const brElements = container.querySelectorAll('br');
      expect(brElements.length).toBeGreaterThan(0);
    });

    it('handles mixed content with line breaks', async () => {
      const content = `# Header
Paragraph with
line breaks.

- List item 1
- List item 2`;

      const { container } = renderWithIntl(<MarkdownContent content={content} />);

      await waitFor(() => {
        expect(screen.getByRole('heading', { level: 1, name: 'Header' })).toBeInTheDocument();

        // Check that text content is present (text may be split by <br> tags)
        expect(container).toHaveTextContent('Paragraph with');
        expect(container).toHaveTextContent('line breaks.');
        expect(screen.getByText('List item 1')).toBeInTheDocument();
        expect(screen.getByText('List item 2')).toBeInTheDocument();
      });
    });

    it('maintains existing markdown features with line breaks', async () => {
      const content = `**Bold text**
with line break

\`code\` and
more text`;

      const { container } = renderWithIntl(<MarkdownContent content={content} />);

      await waitFor(() => {
        // Bold text should still work
        const boldElement = container.querySelector('strong');
        expect(boldElement).toBeInTheDocument();
        expect(boldElement).toHaveTextContent('Bold text');

        // Code should still work
        expect(screen.getByText('code')).toBeInTheDocument();
      });
    });
  });

  describe('URL Overflow Handling', () => {
    it('handles very long URLs without overflow', async () => {
      const longUrl =
        'https://example-docs.com/document/d/1oruk3lcrnhoOXMFzBJB8X6qQ5AtQTmj4XXxXk3xK-3g/edit?usp=sharing&mode=edit&version=1';
      const content = `Check out this document: ${longUrl}

Another very long URL: https://www.example.com/very/long/path/with/many/segments/and/parameters?param1=value1&param2=value2&param3=value3&param4=value4&param5=value5`;

      const { container } = renderWithIntl(<MarkdownContent content={content} />);

      await waitFor(() => {
        expect(screen.getByText(/Check out this document/)).toBeInTheDocument();
        expect(screen.getByText(/Another very long URL/)).toBeInTheDocument();
      });

      // Check that URLs are rendered as links
      const links = container.querySelectorAll('a');
      expect(links.length).toBeGreaterThan(0);

      // Check that links have proper CSS classes for word breaking
      links.forEach((link) => {
        // The CSS should allow the text to break
        expect(link).toBeInTheDocument();
      });
    });

    it('handles markdown links with long URLs', async () => {
      const longUrl =
        'https://example-docs.com/document/d/1oruk3lcrnhoOXMFzBJB8X6qQ5AtQTmj4XXxXk3xK-3g/edit?usp=sharing&mode=edit&version=1';
      const content = `[Click here for the document](${longUrl})`;

      renderWithIntl(<MarkdownContent content={content} />);

      await waitFor(() => {
        const link = screen.getByRole('link', { name: 'Click here for the document' });
        expect(link).toBeInTheDocument();
        expect(link).toHaveAttribute('href', longUrl);
      });
    });

    it('handles multiple long URLs in the same message', async () => {
      const content = `Here are some long URLs:

1. Example Doc: https://example-docs.com/document/d/1oruk3lcrnhoOXMFzBJB8X6qQ5AtQTmj4XXxXk3xK-3g/edit?usp=sharing&mode=edit&version=1
2. Another long URL: https://www.example.com/very/long/path/with/many/segments/and/parameters?param1=value1&param2=value2&param3=value3
3. Third URL: https://api.example.com/v1/records/12345/documents/67890/attachments/abcdef123456789?format=json&include=metadata&sort=created_at`;

      renderWithIntl(<MarkdownContent content={content} />);

      await waitFor(() => {
        expect(screen.getByText(/Here are some long URLs/)).toBeInTheDocument();
        expect(screen.getByText(/Example Doc/)).toBeInTheDocument();
        expect(screen.getByText(/Another long URL/)).toBeInTheDocument();
        expect(screen.getByText(/Third URL/)).toBeInTheDocument();
      });
    });

    it('applies word-break CSS classes to the container', () => {
      const content = 'Test content';
      renderWithIntl(<MarkdownContent content={content} />);

      const markdownContainer = document.querySelector('.prose');
      expect(markdownContainer).toBeInTheDocument();
      expect(markdownContainer).toHaveClass('prose-a:break-all');
      expect(markdownContainer).toHaveClass('prose-a:overflow-wrap-anywhere');
    });
  });

  describe('KaTeX Math Rendering', () => {
    it('renders single-dollar inline math formulas such as $x_i$ and $\\sigma\'_{zz}$', async () => {
      const content = String.raw`The formula $x_i$ and effective stress $\sigma'_{zz} = \sigma_{zz} + \alpha p$ with $K_0 = 0.5$ hold.`;

      const { container } = renderWithIntl(<MarkdownContent content={content} />);

      await waitFor(() => {
        const katexElements = container.querySelectorAll('.katex');
        expect(katexElements.length).toBe(3);
      });
    });

    it('renders LaTeX inline \\(...\\) and display \\[...\\] delimiters as KaTeX', async () => {
      const content = String.raw`Time step \(\Delta t\) and modulus \(E = 30\text{ MPa}\) satisfy:
\[\tau_f = c' + \sigma'_n \tan\varphi'\]`;

      const { container } = renderWithIntl(<MarkdownContent content={content} />);

      await waitFor(() => {
        expect(container.querySelectorAll('.katex-display').length).toBe(1);
        expect(container.querySelectorAll('.katex').length).toBeGreaterThanOrEqual(3);
      });
    });

    it('renders double dollar signs as display math for both multiline and standalone single-line blocks', async () => {
      const content = String.raw`Calculate

$$
x^2 + y^2
$$

and momentum balance:

$$ \nabla \cdot \boldsymbol{\sigma} + \rho \boldsymbol{g} = \boldsymbol{0} $$

for the result.`;

      const { container } = renderWithIntl(<MarkdownContent content={content} />);

      await waitFor(() => {
        expect(container.querySelectorAll('.katex-display').length).toBe(2);
      });
    });

    it('handles shell commands and currency amounts without triggering math mode', async () => {
      const content =
        'Run echo "$FOO_BAR" to see the value. Compare $FOO_BAR and $BAZ_QUX or $HOME/$USER. Cost rose from $100 to $200 (or $29.99 vs $49.99).';

      const { container } = renderWithIntl(<MarkdownContent content={content} />);

      await waitFor(() => {
        expect(container.querySelectorAll('.katex').length).toBe(0);
        expect(container).toHaveTextContent('$FOO_BAR');
        expect(container).toHaveTextContent('$100 to $200');
        expect(container).toHaveTextContent('$29.99 vs $49.99');
      });
    });

    it('preserves math delimiters verbatim inside inline code and fenced code blocks', async () => {
      const content = [
        'Inline `$x_i$` and `\\(\\Delta t\\)` remain code.',
        '',
        '```latex',
        '\\[\\tau_f = c\' + \\sigma\'_n \\tan\\varphi\'\\]',
        '$K_0 = 0.5$',
        '```',
      ].join('\n');

      const { container } = renderWithIntl(<MarkdownContent content={content} />);

      await waitFor(() => {
        expect(container.querySelectorAll('.katex').length).toBe(0);
        expect(container).toHaveTextContent('$x_i$');
        expect(container).toHaveTextContent('\\(\\Delta t\\)');
        expect(container).toHaveTextContent('$K_0 = 0.5$');
      });
    });
  });
});

it('suppresses diagnostic Markdown images without changing the readable reasoning text', () => {
  renderWithIntl(
    <MarkdownContent
      content={'正在检查模型。\n\n![检查](https://example.com/diagnostic.png)'}
      showImages={false}
    />
  );
  expect(screen.getByText('正在检查模型。')).toBeInTheDocument();
  expect(screen.queryByRole('img')).not.toBeInTheDocument();
});

it('renders the existing malformed magnitude table without losing its empty gutter or data cells', () => {
  const { container } = renderWithIntl(<MarkdownContent content={malformedMagnitudeTable} />);
  const table = container.querySelector('table');
  expect(table).not.toBeNull();
  expect(container.querySelectorAll('table')).toHaveLength(1);
  expect([...table!.querySelectorAll('th')].map((cell) => cell.textContent)).toEqual([
    '档',
    '|u| (μm)',
    '',
    '档',
    '|u| (μm)',
  ]);
  expect(
    [...table!.querySelectorAll('tbody tr')].map((row) =>
      [...row.querySelectorAll('td')].map((cell) => cell.textContent)
    )
  ).toEqual(magnitudeTableRows);
});

describe('Editorial booktabs table and decorative emoji stripping (HUB-058)', () => {
  it('renders frameless editorial booktabs tables without boxed cell borders', () => {
    const md = [
      '| 参数项 | 数值 | 状态 |',
      '| --- | --- | --- |',
      '| 时间步长 | 0.002 s | \u{1F7E2} 可以直接实施 |',
      '| 接触法向应力 | 4.25 kPa | \u2705 已校验 |',
    ].join('\n');

    const { container } = renderWithIntl(<MarkdownContent content={md} />);
    const root = container.querySelector('.pc-markdown');
    expect(root).not.toBeNull();
    expect(root!.className).not.toContain('prose-td:border');
    expect(root!.className).not.toContain('prose-th:border');

    const wrapper = container.querySelector('.pc-markdown-table-wrap');
    expect(wrapper).not.toBeNull();
    const table = wrapper!.querySelector('table.pc-editorial-table');
    expect(table).not.toBeNull();
    expect(table).toHaveTextContent('可以直接实施');
    expect(table).toHaveTextContent('已校验');
    expect(table!.textContent).not.toContain('\u{1F7E2}');
    expect(table!.textContent).not.toContain('\u2705');
  });

  it('strips decorative emojis in headings, lists, and prose while preserving code blocks and math symbols', () => {
    const raw = [
      '## \u{1F680} 实施方案',
      '',
      '- \u{1F7E2} 可以直接实施',
      '- \u{1F6E0}\uFE0F 网格参数：\u0394x = 0.02 m，\u2211F_i \u2265 0，\u222B \u03C3 dA \u00B1 0.5 \u00D7 10\u207B\u00B3',
      '- \u{1F4A1} 行内代码保留 `\u{1F7E2} raw_token` 与符号 \u03B1 \u2264 \u03B2',
      '',
      '```python',
      'status = "\u{1F7E2} keep_in_code"',
      '```',
    ].join('\n');

    const cleaned = stripDecorativeEmojis(raw);
    expect(cleaned).toContain('## 实施方案');
    expect(cleaned).toContain('- 可以直接实施');
    expect(cleaned).toContain('- 网格参数：\u0394x = 0.02 m，\u2211F_i \u2265 0，\u222B \u03C3 dA \u00B1 0.5 \u00D7 10\u207B\u00B3');
    expect(cleaned).toContain('`\u{1F7E2} raw_token`');
    expect(cleaned).toContain('status = "\u{1F7E2} keep_in_code"');
    expect(cleaned).not.toContain('\u{1F680}');
    expect(cleaned).not.toContain('\u{1F6E0}');
    expect(cleaned).not.toContain('\u{1F4A1}');

    const { container } = renderWithIntl(<MarkdownContent content={raw} />);
    expect(container.querySelector('h2')).toHaveTextContent('实施方案');
    expect(container.querySelector('code')).toHaveTextContent('\u{1F7E2} raw_token');
    expect(container.querySelector('[data-testid="markdown-code-block"]')).toHaveTextContent(
      'status = "\u{1F7E2} keep_in_code"'
    );
  });

  it('protects single-dollar inline math, link/bare URLs with **, and outer-pipeless GFM tables', () => {
    const mathInput = '双对偶空间 $A^{**} + B^{**}$ 的性质，以及 \\(C^{**} + D^{**}\\) 的对偶。';
    expect(normalizeCjkEmphasis(mathInput)).toBe(mathInput);
    const { container: mathContainer } = renderWithIntl(<MarkdownContent content={mathInput} />);
    expect(mathContainer.textContent).not.toContain('\uE000');
    expect(mathContainer.innerHTML).not.toContain('\uE000');
    expect(mathContainer.querySelectorAll('.katex').length).toBeGreaterThanOrEqual(2);

    const urlTarget = 'https://example.com/glob/**(foo)**/bar';
    const urlInput = `参见 [文档](${urlTarget}) 与裸链接 ${urlTarget} ，以及**“前开后闭”**说明。`;
    expect(normalizeCjkEmphasis(`裸链接 ${urlTarget}，以及**“前开后闭”**`)).toContain(urlTarget);
    expect(normalizeCjkEmphasis(urlInput)).toContain(`[文档](${urlTarget})`);
    const { container: urlContainer } = renderWithIntl(<MarkdownContent content={urlInput} />);
    const links = [...urlContainer.querySelectorAll('a')];
    expect(links.length).toBeGreaterThanOrEqual(2);
    for (const link of links) {
      expect(link.getAttribute('href')).toBe(urlTarget);
      expect(link.getAttribute('href')).not.toContain('%EE%80%80');
    }
    expect(urlContainer.querySelector('strong')?.textContent).toBe('“前开后闭”');
    expect(urlContainer.textContent).not.toContain('\uE000');

    const pipelessTable = 'ColA | ColB\n- | -\n1 | 2';
    expect(normalizeListBoundaries(pipelessTable)).toBe(pipelessTable);
    const { container: tableContainer } = renderWithIntl(<MarkdownContent content={pipelessTable} />);
    const table = tableContainer.querySelector('table');
    expect(table).not.toBeNull();
    expect([...table!.querySelectorAll('th')].map((th) => th.textContent)).toEqual(['ColA', 'ColB']);
    expect([...table!.querySelectorAll('td')].map((td) => td.textContent)).toEqual(['1', '2']);
  });

  it('keeps fenced CodeBlock on a single 0.92em step with inherit wrapper inside <pre>', () => {
    const { container } = renderWithIntl(
      <MarkdownContent content={'```ts\nconst dt = 1e-3;\n```'} />
    );
    const pre = container.querySelector('.pc-markdown pre');
    expect(pre).not.toBeNull();
    const block = pre!.querySelector('[data-testid="markdown-code-block"]');
    expect(block).not.toBeNull();
    const code = block!.querySelector('code') as HTMLElement | null;
    expect(code).not.toBeNull();
    expect(code!.style.fontSize).toBe('0.92em');
    expect(code!.parentElement?.style.fontSize).toBe('inherit');
  });
});
