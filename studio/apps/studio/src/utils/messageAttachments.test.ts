import { describe, expect, it } from 'vitest';
import { messageAttachments } from './messageAttachments';

describe('message attachment presentation', () => {
  it('shows instructed faces once in new and historical messages, even with escaped Windows paths', () => {
    const first = 'C:\\project\\栏杆 · Face79.模型引用.json';
    const second = 'C:\\project\\栏杆 · Face80.模型引用.json';
    const text = ['独立指令', 'Face79\n这个粗一点', JSON.stringify(first),
      'Face80\n保留', JSON.stringify(second)].join('\n');
    for (const message of [text, text + ' "' + first + '" "' + second + '"']) {
      expect(messageAttachments(message)).toEqual({
        body: '独立指令\nFace79\n这个粗一点\nFace80\n保留',
        files: [
          { path: first, name: '栏杆 · Face79.模型引用.json' },
          { path: second, name: '栏杆 · Face80.模型引用.json' },
        ],
      });
    }
  });
  it('shows filename chips for appended absolute paths with spaces and Chinese names', () => {
    const result = messageAttachments('请处理几何 "C:\\项目 空间\\地形.obj" "/tmp/model.stl"');
    expect(result.body).toBe('请处理几何');
    expect(result.files.map((file) => file.name)).toEqual(['地形.obj', 'model.stl']);
    expect(result.files[0].path).toBe('C:\\项目 空间\\地形.obj');
  });
  it('does not rewrite prose, relative paths or code examples', () => {
    for (const text of [
      '读取 "C:\\model.obj" 后检查',
      '名字是 "模型"',
      '打开 "models/a.obj"',
      '```\n"/tmp/file"',
    ]) {
      expect(messageAttachments(text)).toEqual({ body: text, files: [] });
    }
  });
  it('keeps a real reference attachment outside a closed code example as a card', () => {
    expect(messageAttachments('```python\nprint(1)\n``` "E:/项目/孔.模型引用.json"')).toEqual({
      body: '```python\nprint(1)\n```',
      files: [{ path: 'E:/项目/孔.模型引用.json', name: '孔.模型引用.json' }],
    });
  });
});
