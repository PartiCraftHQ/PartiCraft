import { describe, expect, it } from 'vitest';
import { assistantDisplayText } from './assistantPresentation';

describe('localized assistant activity presentation', () => {
  it('preserves public tool preambles and questions in either language', () => {
    expect(assistantDisplayText("I'll import the file.", true, false, 'zh-CN')).toBe(
      "I'll import the file."
    );
    expect(assistantDisplayText('正在导入文件。', true, false, 'zh-CN')).toBe('正在导入文件。');
  });
  it('streams Chinese replies and preserves completed English or code replies', () => {
    expect(assistantDisplayText('计算结果如下', false, true, 'zh-CN')).toBe('计算结果如下');
    expect(assistantDisplayText('The result is ready.', false, false, 'zh-CN')).toBe(
      'The result is ready.'
    );
    expect(assistantDisplayText('print(42)', false, false, 'zh-CN')).toBe('print(42)');
  });
  it('preserves public streamed English and code without guessing its intent from the interface language', () => {
    expect(assistantDisplayText("I'll import", false, true, 'zh-CN')).toBe("I'll import");
    expect(assistantDisplayText('I will explain', false, true, 'en')).toBe('I will explain');
  });
});
