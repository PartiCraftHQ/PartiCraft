import { render } from '@testing-library/react';
import { describe, expect, it, vi } from 'vitest';
import MarkdownContent from './MarkdownContent';
import { IntlTestWrapper } from '../i18n/test-utils';
import { malformedMagnitudeTable, magnitudeTableRows } from './__fixtures__/markdownMagnitudeTable';

vi.mock('../acp/sessions', () => ({ acpGetSessionListItem: vi.fn() }));

function rows(table: HTMLTableElement) {
  return [...table.querySelectorAll('tbody tr')].map((row) =>
    [...row.querySelectorAll('td')].map((cell) => cell.textContent)
  );
}

describe('real MarkdownContent table completion and block boundaries', () => {
  it('reparses a streaming magnitude table through completion without retaining a partial paragraph', () => {
    const lines = malformedMagnitudeTable.split('\n');
    const source = (table: string) => `图上信息\n\n${table}`;
    const result = render(<MarkdownContent content={source(lines.slice(0, 3).join('\n'))} />, {
      wrapper: IntlTestWrapper,
    });
    result.rerender(<MarkdownContent content={source(lines.slice(0, 4).join('\n'))} />);
    expect(rows(result.container.querySelector('table')!)).toEqual(magnitudeTableRows.slice(0, 2));
    result.rerender(
      <MarkdownContent content={`${source(malformedMagnitudeTable)}\n\n范围说明：单位为微米。`} />
    );
    expect(result.container.querySelectorAll('table')).toHaveLength(1);
    expect(rows(result.container.querySelector('table')!)).toEqual(magnitudeTableRows);
    expect(result.container.querySelectorAll('p')).toHaveLength(2);
    expect(result.container.querySelector('p:last-child')).toHaveTextContent(
      '范围说明：单位为微米。'
    );
  });

  it('handles CRLF and full-width Chinese units between a list and a following block', () => {
    const magnitude = malformedMagnitudeTable
      .replaceAll('(μm)', '（微米）')
      .replaceAll('\n', '\r\n');
    const original = `- 视角：等轴测\r\n- 颜色：位移幅值 |u|\r\n\r\n${magnitude}\r\n\r\n> 保留完整数据。`;
    const result = render(<MarkdownContent content={original} />, { wrapper: IntlTestWrapper });
    const table = result.container.querySelector('table')!;
    expect([...table.querySelectorAll('th')].map((cell) => cell.textContent)).toEqual([
      '档',
      '|u| （微米）',
      '',
      '档',
      '|u| （微米）',
    ]);
    expect(rows(table)).toEqual(magnitudeTableRows);
    expect(result.container.querySelectorAll('ul li')).toHaveLength(2);
    expect(result.container.querySelector('blockquote')).toHaveTextContent('保留完整数据。');
    expect(original).toContain(magnitude);
  });

  it('keeps a complete escaped one-row GFM table valid while surrounding prose streams', () => {
    const table = '| 场 | \\|u\\|（微米） |\n|---|---:|\n| 最大值 | 21.80 |';
    const result = render(<MarkdownContent content={table} />, { wrapper: IntlTestWrapper });
    result.rerender(<MarkdownContent content={`数据如下：\n\n${table}\n\n下一步`} />);
    expect(result.container.querySelectorAll('table')).toHaveLength(1);
    expect([...result.container.querySelectorAll('th')].map((cell) => cell.textContent)).toEqual([
      '场',
      '|u|（微米）',
    ]);
    expect(rows(result.container.querySelector('table')!)).toEqual([['最大值', '21.80']]);
    expect(result.container.querySelector('th:last-child')).toHaveStyle({ textAlign: 'right' });
  });
});
