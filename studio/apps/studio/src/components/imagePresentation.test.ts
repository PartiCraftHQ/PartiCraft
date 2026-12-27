import { expect, it } from 'vitest';
import type { Message } from '../types/message';
import { finalImageSources, imageSourceKey, isDeliverableImage, splitMarkdownImages } from './imagePresentation';

it('matches the same authorized delivery by absolute or relative Markdown path', () => {
  expect(imageSourceKey('F:/project/reports/压力.png')).toBe('reports/压力.png');
  const messages = [
    {
      role: 'assistant',
      metadata: { userVisible: true, agentVisible: true },
      content: [
        { type: 'text', text: '![成果](<reports/压力 (Pa).png>)\n![模型](reports/模型(完成).png)' },
      ],
    },
  ] as Message[];
  expect([...finalImageSources(messages)]).toEqual([
    'reports/压力 (pa).png',
    'reports/模型(完成).png',
  ]);
  expect(imageSourceKey('https://example.com/figure.png')).toBeNull();
});

it('requires explicit deliverable metadata only for tool images', () => {
  expect(isDeliverableImage({ type: 'image', data: 'x', mimeType: 'image/png' })).toBe(false);
  expect(
    isDeliverableImage({
      type: 'image',
      data: 'x',
      mimeType: 'image/png',
      _meta: { 'particraft/presentation': 'diagnostic' },
    })
  ).toBe(false);
  expect(
    isDeliverableImage({
      type: 'image',
      data: 'x',
      mimeType: 'image/png',
      _meta: { 'particraft/presentation': 'deliverable' },
    })
  ).toBe(true);
});

it('accepts an explicit structured intent while a per-image diagnostic tag still takes precedence', () => {
  const image = { type: 'image', data: 'x', mimeType: 'image/png' } as const;
  expect(isDeliverableImage(image, { image_presentation: 'deliverable' })).toBe(true);
  expect(
    isDeliverableImage(
      { ...image, _meta: { 'particraft/presentation': 'diagnostic' } },
      { image_presentation: 'deliverable' }
    )
  ).toBe(false);
});

it('extracts balanced destinations without leaving the filename suffix behind', () => {
  const result = splitMarkdownImages('图 ![孔压](reports/测试(3).png) ![图](reports/图(1(2)).png "标题")');
  expect(result.text.trim()).toBe('图');
  expect(result.images.map(image => image.src)).toEqual(['reports/测试(3).png', 'reports/图(1(2)).png']);
  expect(splitMarkdownImages('![A](reports/图(1.png)').images).toEqual([]);
  expect(splitMarkdownImages('![B](<reports/图 (3).png>)').images[0].src).toBe('reports/图 (3).png');
});
