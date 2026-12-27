import { afterEach, expect, it, vi } from 'vitest';
import { fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { IntlTestWrapper } from '../i18n/test-utils';
import {
  ProjectFileSessionContext,
  ProjectFileSessionVisibleContext,
} from '../projects/ProjectFileContext';
import { acpGetSessionListItem } from '../acp/sessions';
import ImageGallery from './ImageGallery';
import ImageLightbox from './ImageLightbox';
import ImagePreview from './ImagePreview';

vi.mock('../acp/sessions', () => ({ acpGetSessionListItem: vi.fn() }));
const original = window.electron.chatImages;
afterEach(() => {
  window.electron.chatImages = original;
  vi.restoreAllMocks();
});

function gallery(visible = true, source = 'one') {
  return (
    <ProjectFileSessionContext.Provider value="a">
      <ProjectFileSessionVisibleContext.Provider value={visible}>
        <ImageLightbox>
          <ImagePreview src={`https://example.test/${source}.png`} alt={source} />
          <ImagePreview src="https://example.test/two.png" alt="two" />
          <ImagePreview
            sessionId="other"
            src="https://example.test/private.png"
            alt="other session"
          />
        </ImageLightbox>
      </ProjectFileSessionVisibleContext.Provider>
    </ProjectFileSessionContext.Provider>
  );
}

it('navigates current conversation images by arrows and keyboard with honest boundaries', () => {
  render(gallery(), { wrapper: IntlTestWrapper });
  fireEvent.click(screen.getAllByRole('button', { name: 'View full-size image' })[0]);
  let dialog = screen.getByRole('dialog');
  expect(dialog).toHaveAccessibleName('one');
  expect(within(dialog).getByRole('button', { name: 'Previous image' })).toBeDisabled();
  fireEvent.click(within(dialog).getByRole('button', { name: 'Next image' }));
  dialog = screen.getByRole('dialog');
  expect(dialog).toHaveAccessibleName('two');
  expect(within(dialog).getByText('2 of 2')).toBeInTheDocument();
  expect(within(dialog).getByRole('button', { name: 'Next image' })).toBeDisabled();
  fireEvent.keyDown(dialog, { key: 'ArrowLeft' });
  expect(screen.getByRole('dialog')).toHaveAccessibleName('one');
});

it('closes on conversation hiding or source replacement and never resurrects the old portal', () => {
  const { rerender } = render(gallery(), { wrapper: IntlTestWrapper });
  fireEvent.click(screen.getAllByRole('button', { name: 'View full-size image' })[0]);
  rerender(gallery(false));
  expect(screen.queryByRole('dialog')).not.toBeInTheDocument();
  rerender(gallery());
  expect(screen.queryByRole('dialog')).not.toBeInTheDocument();
  fireEvent.click(screen.getAllByRole('button', { name: 'View full-size image' })[0]);
  rerender(gallery(true, 'replacement'));
  expect(screen.queryByRole('dialog')).not.toBeInTheDocument();
  rerender(gallery());
  expect(screen.queryByRole('dialog')).not.toBeInTheDocument();
});

it('includes collapsed reply images, loads unseen pages on demand and menus use the displayed file', async () => {
  const read = vi
    .fn()
    .mockImplementation(async ({ filePath }) => ({ dataUrl: `data:image/png;base64,${filePath}` }));
  const menu = vi.fn().mockResolvedValue(undefined);
  window.electron.chatImages = { read, menu };
  vi.mocked(acpGetSessionListItem).mockResolvedValue({ workingDir: 'D:/A' } as Awaited<
    ReturnType<typeof acpGetSessionListItem>
  >);
  render(
    <ProjectFileSessionContext.Provider value="a">
      <ImageLightbox>
        <ImageGallery
          images={[1, 2, 3, 4].map((n) => ({
            key: String(n),
            src: `/reports/${n}.png`,
            alt: `Image ${n}`,
          }))}
        />
      </ImageLightbox>
    </ProjectFileSessionContext.Provider>,
    { wrapper: IntlTestWrapper }
  );
  await screen.findByRole('img', { name: 'Image 1' });
  expect(read.mock.calls.some(([file]) => file.filePath === 'reports/4.png')).toBe(false);
  fireEvent.click(screen.getAllByRole('button', { name: 'View full-size image' })[0]);
  for (let n = 0; n < 3; n++) fireEvent.click(screen.getByRole('button', { name: 'Next image' }));
  const dialog = screen.getByRole('dialog');
  const image = await within(dialog).findByRole('img', { name: 'Image 4' });
  expect(read).toHaveBeenCalledWith({
    directory: 'D:/A',
    sessionId: 'a',
    filePath: 'reports/4.png',
  });
  fireEvent.contextMenu(image, { clientX: 10, clientY: 20 });
  await waitFor(() =>
    expect(menu).toHaveBeenCalledWith({
      x: 10,
      y: 20,
      file: { directory: 'D:/A', sessionId: 'a', filePath: 'reports/4.png' },
    })
  );
});
