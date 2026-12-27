import { expect, it } from 'vitest';
import { fireEvent, render, screen } from '@testing-library/react';
import { IntlTestWrapper } from '../i18n/test-utils';
import ImageGallery from './ImageGallery';
import { splitMarkdownImages, uniqueGalleryImages } from './imagePresentation';

const image = (index: number) => ({
  key: `image-${index}`,
  src: `data:image/png;base64,${index}`,
  alt: `图 ${index}`,
});

it('shows at most three images in one row and expands the rest on request', () => {
  render(<ImageGallery images={[1, 2, 3, 4, 5].map(image)} />, { wrapper: IntlTestWrapper });
  expect(screen.getAllByRole('img')).toHaveLength(3);
  expect(screen.getByTestId('image-gallery').firstElementChild).toHaveClass('grid-cols-3');
  for (const img of screen.getAllByRole('img')) expect(img).toHaveClass('h-36', 'w-full');
  const toggle = screen.getByRole('button', { name: /2/ });
  expect(toggle).toHaveAttribute('aria-expanded', 'false');
  fireEvent.click(toggle);
  expect(screen.getAllByRole('img')).toHaveLength(5);
  fireEvent.click(screen.getByRole('button', { expanded: true }));
  expect(screen.getAllByRole('img')).toHaveLength(3);
});

it('offers no expand control for three or fewer images', () => {
  render(<ImageGallery images={[1, 2].map(image)} />, { wrapper: IntlTestWrapper });
  expect(screen.getAllByRole('img')).toHaveLength(2);
  expect(screen.queryByRole('button', { expanded: false })).not.toBeInTheDocument();
});

it('moves standalone Markdown images out of text but keeps code untouched', () => {
  const { text, images } = splitMarkdownImages(
    '结果如下：\n\n![压力](reports/压力.png)\n![速度](<reports/速度 云图.png> "速度")\n\n`![代码](x.png)`\n```\n![块](y.png)\n```'
  );
  expect(images.map((item) => item.src)).toEqual(['reports/压力.png', 'reports/速度 云图.png']);
  expect(text).toContain('结果如下：');
  expect(text).not.toContain('reports/压力.png');
  expect(text).toContain('`![代码](x.png)`');
  expect(text).toContain('![块](y.png)');
});

it('keeps the first, most important copy of a repeated source', () => {
  const unique = uniqueGalleryImages([
    { key: 'a', src: 'reports/a.png' },
    { key: 'b', src: 'data:image/png;base64,eA==', sourcePath: 'D:/p/reports/a.png' },
    { key: 'c', src: 'reports/c.png' },
  ]);
  expect(unique.map((item) => item.key)).toEqual(['a', 'c']);
});
