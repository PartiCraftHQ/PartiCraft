import { describe, expect, it } from 'vitest';
import { projectFilePath, remarkProjectFiles } from './projectFileLinks';

describe('project file link recognition', () => {
  it('accepts Chinese relative paths, encoded links, and local Windows paths', () => {
    expect(projectFilePath('reports/模型参数表.md')).toBe('reports/模型参数表.md');
    expect(projectFilePath('project-file:reports%2F%E6%A8%A1%E5%9E%8B.md')).toBe('reports/模型.md');
    expect(projectFilePath('D:\\项目\\reports\\参数.md')).toBe('D:/项目/reports/参数.md');
    expect(projectFilePath('file:///D:/项目/reports/参数.md')).toBe('D:/项目/reports/参数.md');
  });
  it('normalizes legacy workspace API destinations to conversation-relative assets', () => {
    expect(projectFilePath('/api/workspace/files/reports/通孔底板.png')).toBe(
      'reports/通孔底板.png'
    );
    expect(projectFilePath('/api/workspace/files/reports/%E5%8E%8B%E5%8A%9B.png')).toBe(
      'reports/压力.png'
    );
    expect(projectFilePath('project-file:%2Fapi%2Fworkspace%2Ffiles%2Fmodels%2F底板.step')).toBe(
      'models/底板.step'
    );
    expect(projectFilePath('/api/workspace/files/../private.png')).toBeNull();
    expect(projectFilePath('/api/workspace/files/%2e%2e/private.png')).toBeNull();
    expect(projectFilePath('/api/workspace/files/C:/private.png')).toBeNull();
    expect(projectFilePath('/api/workspace/files//reports/pressure.png')).toBeNull();
    expect(projectFilePath('/api/workspace/files/private.png')).toBeNull();
  });
  it.each(['reports', 'models', 'inputs', 'results', 'scripts', 'runs'])(
    'normalizes a web-root %s asset to the current conversation',
    (folder) => {
      expect(projectFilePath(`/${folder}/安装底板_60x40x8_立柱Ø20x25.png`)).toBe(
        `${folder}/安装底板_60x40x8_立柱Ø20x25.png`
      );
    }
  );
  it('decodes web-root assets without changing explicit absolute filesystem paths', () => {
    expect(projectFilePath('/reports/%E5%8E%8B%E5%8A%9B.png')).toBe('reports/压力.png');
    expect(projectFilePath('project-file:%2Freports%2F压力.png')).toBe('reports/压力.png');
    expect(projectFilePath('F:/项目/reports/压力.png')).toBe('F:/项目/reports/压力.png');
    expect(projectFilePath('/archive/reports/压力.png')).toBe('/archive/reports/压力.png');
    expect(projectFilePath('/reports-archive/压力.png')).toBe('/reports-archive/压力.png');
    expect(projectFilePath('file:///reports/压力.png')).toBe('/reports/压力.png');
    expect(projectFilePath('file://localhost/models/模型.step')).toBe('/models/模型.step');
  });
  it('rejects remote URLs, traversal, UNC, control characters and invalid encoding', () => {
    for (const value of [
      'https://example.com/file.md',
      'javascript:alert(1)',
      '../other/reports/a.md',
      'reports/%2e%2e/private.md',
      '/reports/%2e%2e/private.md',
      '//reports/压力.png',
      '\\\\server\\private.md',
      'file://server/private.md',
      '%broken',
      'reports/\u0000a.md',
    ]) {
      expect(projectFilePath(value)).toBeNull();
    }
  });
  it('preserves literal % in Chinese engineering filenames while decoding valid UTF-8 %XX sequences', () => {
    expect(projectFilePath('models/砂土_含水率15%_模型.step')).toBe(
      'models/砂土_含水率15%_模型.step'
    );
    expect(projectFilePath('reports/压实度95%_报告.pdf')).toBe('reports/压实度95%_报告.pdf');
    expect(projectFilePath('models/试样15%ab_模型.step')).toBe('models/试样15%ab_模型.step');
    expect(projectFilePath('project-file:models/砂土_含水率15%_模型.step')).toBe(
      'models/砂土_含水率15%_模型.step'
    );
    expect(projectFilePath('file:///D:/工程/models/砂土_含水率15%_模型.step')).toBe(
      'D:/工程/models/砂土_含水率15%_模型.step'
    );
    expect(projectFilePath('models/%E4%B8%AD%E6%96%87.step')).toBe('models/中文.step');
    expect(
      projectFilePath(
        'project-file:models%2F%E7%A0%82%E5%9C%9F_%E5%90%AB%E6%B0%B4%E7%8E%8715%25_%E6%A8%A1%E5%9E%8B.step'
      )
    ).toBe('models/砂土_含水率15%_模型.step');
  });
});

it.each(['15%20', '15%2F', '15%_', '15%25'])('round-trips literal %s in inline code', (part) => {
  const value = `models/含水率${part}模型.step`;
  const node = { type: 'inlineCode', value, url: '' };
  remarkProjectFiles({ enabled: true })(node);
  expect(projectFilePath(node.url)).toBe(value);
  const uri = { type: 'inlineCode', value: 'project-file:models%2Ffile%20name.step', url: '' };
  remarkProjectFiles({ enabled: true })(uri);
  expect(projectFilePath(uri.url)).toBe('models/file name.step');
});
