import { afterEach, expect, it, vi } from 'vitest';
import { fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { IntlTestWrapper } from '../i18n/test-utils';
import { ProjectFileSessionContext } from '../projects/ProjectFileContext';
import { acpGetSessionListItem } from '../acp/sessions';
import ImagePreview from './ImagePreview';

vi.mock('../acp/sessions', () => ({ acpGetSessionListItem: vi.fn() }));
const original = window.electron.chatImages;
afterEach(() => {
  window.electron.chatImages = original;
  vi.restoreAllMocks();
});

it.each([
  'project-file:reports%2F压力.png',
  '/reports/压力.png',
  '/reports/%E5%8E%8B%E5%8A%9B.png',
  '/api/workspace/files/reports/压力.png',
  '/api/workspace/files/reports/%E5%8E%8B%E5%8A%9B.png',
])(
  'reads a final local image through its conversation, centered at half width with a themed border (%s)',
  async (source) => {
    const read = vi.fn().mockResolvedValue({
      dataUrl: 'data:image/png;base64,dGVzdA==',
      filePath: 'D:/甲/reports/压力.png',
    });
    const menu = vi.fn().mockResolvedValue(undefined);
    window.electron.chatImages = { read, menu };
    vi.mocked(acpGetSessionListItem).mockResolvedValue({ workingDir: 'D:/甲' } as Awaited<
      ReturnType<typeof acpGetSessionListItem>
    >);
    render(
      <ProjectFileSessionContext.Provider value="session-a">
        <ImagePreview src={source} alt="压力曲线" variant="deliverable" />
      </ProjectFileSessionContext.Provider>,
      { wrapper: IntlTestWrapper }
    );
    const image = await screen.findByRole('img', { name: '压力曲线' });
    expect(read).toHaveBeenCalledWith({
      directory: 'D:/甲',
      sessionId: 'session-a',
      filePath: 'reports/压力.png',
    });
    expect(image.closest('.image-preview')).toHaveClass('items-center');
    expect(image.closest('button')).toHaveClass('w-1/2');
    expect(image).toHaveClass('border', 'border-border-primary', 'max-w-full');
    fireEvent.contextMenu(image, { clientX: 120, clientY: 220 });
    expect(menu).toHaveBeenCalledWith({
      x: 120,
      y: 220,
      file: { directory: 'D:/甲', sessionId: 'session-a', filePath: 'reports/压力.png' },
    });
    fireEvent.click(image);
    const dialog = await screen.findByRole('dialog');
    expect(within(dialog).getByRole('img')).toHaveClass('max-w-[90vw]', 'max-h-[88vh]');
    expect(within(dialog).getByRole('img')).not.toHaveClass('w-1/2');
  }
);

it('loads the native-modeling reply screenshot from its conversation reports directory', async () => {
  const filename = '安装底板_60x40x8_立柱Ø20x25.png';
  const read = vi.fn().mockResolvedValue({
    dataUrl: 'data:image/png;base64,dGVzdA==',
    filePath: `D:/甲/reports/${filename}`,
  });
  window.electron.chatImages = { read, menu: vi.fn() };
  vi.mocked(acpGetSessionListItem).mockResolvedValue({ workingDir: 'D:/甲' } as Awaited<
    ReturnType<typeof acpGetSessionListItem>
  >);
  render(
    <ImagePreview
      sessionId="session-a"
      src={`/reports/${filename}`}
      alt="安装底板"
      variant="deliverable"
    />,
    { wrapper: IntlTestWrapper }
  );
  expect(await screen.findByRole('img', { name: '安装底板' })).toHaveAttribute(
    'src',
    'data:image/png;base64,dGVzdA=='
  );
  expect(read).toHaveBeenCalledWith({
    directory: 'D:/甲',
    sessionId: 'session-a',
    filePath: `reports/${filename}`,
  });
});

it('keeps user inline attachments visible and offers pixel copying without inventing a file location', () => {
  const menu = vi.fn().mockResolvedValue(undefined);
  window.electron.chatImages = { read: vi.fn(), menu };
  render(<ImagePreview src="data:image/png;base64,dGVzdA==" />, { wrapper: IntlTestWrapper });
  const image = screen.getByRole('img');
  expect(image.closest('button')).toHaveClass('max-w-40');
  expect(image.closest('button')).not.toHaveClass('w-1/2');
  expect(image).not.toHaveClass('border', 'border-border-primary');
  fireEvent.contextMenu(image, { clientX: 25, clientY: 35 });
  expect(menu).toHaveBeenCalledWith({ x: 25, y: 35 });
  expect(window.electron.chatImages.read).not.toHaveBeenCalled();
});

it('does not fall back to a raw filesystem URL when image authorization fails', async () => {
  window.electron.chatImages = {
    read: vi.fn().mockRejectedValue(new Error('not authorized')),
    menu: vi.fn(),
  };
  vi.mocked(acpGetSessionListItem).mockResolvedValue({ workingDir: 'D:/甲' } as Awaited<
    ReturnType<typeof acpGetSessionListItem>
  >);
  render(
    <ImagePreview sessionId="session-a" src="F:/其他项目/reports/压力.png" variant="deliverable" />,
    { wrapper: IntlTestWrapper }
  );
  await waitFor(() => expect(screen.getByRole('status')).toHaveTextContent('Unable to load image'));
  expect(screen.queryByRole('img')).not.toBeInTheDocument();
});
