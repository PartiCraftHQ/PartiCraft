import { describe, expect, it } from 'vitest';
import { render } from '@testing-library/react';
import ReactMarkdown from 'react-markdown';
import remarkGfm from 'remark-gfm';
import remarkBreaks from 'remark-breaks';
import remarkMath from 'remark-math';
import { remarkCompatibleTables } from './remarkCompatibleTables';
import { malformedMagnitudeTable, magnitudeTableRows } from './__fixtures__/markdownMagnitudeTable';

function markdown(source: string, compatible = true) {
  return render(
    <ReactMarkdown
      remarkPlugins={[
        remarkGfm,
        remarkBreaks,
        [remarkMath, { singleDollarTextMath: false }],
        ...(compatible ? [remarkCompatibleTables] : []),
      ]}
    >
      {source}
    </ReactMarkdown>
  ).container;
}

describe('remarkCompatibleTables with the real Markdown parser', () => {
  it('covers the actual malformed source rejected by ordinary GFM', () => {
    expect(markdown(malformedMagnitudeTable, false).querySelector('table')).toBeNull();
    const table = markdown(malformedMagnitudeTable).querySelector('table');
    expect(table).not.toBeNull();
    expect([...table!.querySelectorAll('th')].map((cell) => cell.textContent)).toEqual([
      '档', '|u| (μm)', '', '档', '|u| (μm)',
    ]);
    expect(
      [...table!.querySelectorAll('tbody tr')].map((row) =>
        [...row.querySelectorAll('td')].map((cell) => cell.textContent)
      )
    ).toEqual(magnitudeTableRows);
  });

  it('restores the one explicit empty gutter while preserving existing alignment', () => {
    const table = markdown('|a| |b|\n|:---|---:|\n|1| |2|\n|3| |4|').querySelector('table');
    expect(table!.querySelectorAll('th')).toHaveLength(3);
    expect(table!.querySelector('th:first-child')).toHaveStyle({ textAlign: 'left' });
    expect(table!.querySelector('th:last-child')).toHaveStyle({ textAlign: 'right' });
    expect(table!.querySelectorAll('td')).toHaveLength(6);
    expect([...table!.querySelectorAll('tbody tr')].map((row) => row.children[1].textContent)).toEqual(['', '']);
  });

  it('changes only the rejected table among neighboring prose and a valid table', () => {
    const source = 'Before |u| (m)\n\n' + malformedMagnitudeTable + '\n\nAfter\n\n|a|b|\n|---|---|\n|c|d|';
    const result = markdown(source);
    expect(result.querySelectorAll('table')).toHaveLength(2);
    expect(result).toHaveTextContent('Before |u| (m)');
    expect(result).toHaveTextContent('After');
    expect(
      [...result.querySelector('table:last-child')!.querySelectorAll('th, td')].map(
        (cell) => cell.textContent
      )
    ).toEqual(['a', 'b', 'c', 'd']);
  });

  it.each([
    ['valid escaped magnitude table', '| 档 | \\|u\\| (μm) |\n|---|---|\n|1|1.50|\n|2|3.19|'],
    ['valid delimiter columns', '|a|u|b|\n|---|---|---|\n|1|2|3|\n|4|5|6|'],
    ['valid code/math/link cells', '|a|b|\n|---|---|\n|`x`|[data](reports/data.csv)|\n|$$x^2$$|2|'],
    ['plain magnitude prose', '位移幅值 |u| (μm)。\n其范围为1至2。'],
    ['fenced code', '```text\n' + malformedMagnitudeTable + '\n```'],
    ['indented code', malformedMagnitudeTable.split('\n').map((line) => '    ' + line).join('\n')],
    ['inline code in rejected table', malformedMagnitudeTable.replaceAll('|u| (μm)', '`|u| (μm)`')],
    ['display math', '$$\n' + malformedMagnitudeTable + '\n$$'],
    ['inline math', malformedMagnitudeTable.replaceAll('|u| (μm)', '$$|u|$$ (μm)')],
    ['two possible empty gutters', '|a| | |b|\n|---|---|---|\n|1| | |2|\n|3| | |4|'],
    ['inconsistent body width', malformedMagnitudeTable.replace('| 6 | 9.96 – 11.65 | | 12 | 20.11 – 21.80 |', '| 6 | 9.96 – 11.65 | 12 | 20.11 – 21.80 |')],
    ['missing nonempty column delimiter', '|a|middle|b|\n|---|---|\n|1|2|3|\n|4|5|6|'],
    ['bare magnitude without unit', '|a| |x| |\n|---|---|\n|1|2|\n|3|4|'],
    ['unframed ambiguous lines', 'a | |u| (m)\n--- | ---\n1 | 2\n3 | 4'],
    ['one incomplete streaming row', malformedMagnitudeTable.split('\n').slice(0, 3).join('\n')],
    ['link inside rejected table', malformedMagnitudeTable.replace('1.50 – 3.19', '[data](reports/data.csv)')],
    ['raw HTML block', '<div>\n' + malformedMagnitudeTable + '\n</div>'],
    ['blockquote', malformedMagnitudeTable.split('\n').map((line) => '> ' + line).join('\n')],
  ])('preserves %s exactly as rendered by the ordinary parser', (_name, source) => {
    expect(markdown(source).innerHTML).toBe(markdown(source, false).innerHTML);
  });
});
