import { describe, expect, it } from 'vitest';
import {
  formatReleaseTime,
  isNewerRelease,
  parseReleaseNotesMarkdown,
  releaseVersion,
} from '../appUpdates';

describe('GitHub release summaries', () => {
  it('preserves bold leads and removes Markdown, metadata and checksum noise', () => {
    const body = [
      '<!-- hidden',
      '- do not show -->',
      '###',
      '## Changes',
      '',
      '- **Model tree.** Open [files](https://example.test) in `Studio`.',
      '* **回放**：修复定位',
      '1. Faster `export`',
      '2. **No detail**',
      '### SHA-256',
      '| File | SHA256 |',
      '|---|---|',
      'setup.exe  ' + 'a'.repeat(64),
      '**Plus 21 more bug fixes and performance improvements.**',
      '**Full Changelog**: https://github.com/a/b/compare/v1...v2',
    ];
    expect(parseReleaseNotesMarkdown(body.join('\r\n'))).toMatchObject({
      items: [
        { lead: 'Model tree.', detail: 'Open files in Studio.' },
        { lead: '回放', detail: '修复定位' },
        { detail: 'Faster export' },
        { lead: 'No detail', detail: '' },
      ],
      omittedCount: 0,
      footer: 'Plus 21 more bug fixes and performance improvements.',
    });
  });

  it.each([
    'Highlights',
    'Features',
    "What's New",
    'What’s New',
    'Enhancements',
    '主要更新',
    '新特性',
    '核心更新',
    '功能改进',
  ])('honors the %s heading over prefixes', (heading) => {
    const notes = parseReleaseNotesMarkdown(
      '## ' + heading + '\n- Fix workflows faster\n### Details\n- 修复工具'
    );
    expect(notes.features).toEqual([{ detail: 'Fix workflows faster' }, { detail: '修复工具' }]);
    expect(notes.fixes).toEqual([]);
  });

  it.each([
    'Bug Fixes',
    'Fixes',
    'Stability',
    '错误修复',
    '问题修复',
    '错误与稳定性修复',
    'Bug 修复',
  ])('keeps all 14 entries under %s and the original order', (heading) => {
    const body = Array.from({ length: 14 }, (_, i) => '- Change ' + (i + 1)).join('\n');
    const notes = parseReleaseNotesMarkdown(
      '## Highlights\n- First\n### ' + heading + '\n' + body + '\n## Other\n- Last'
    );
    expect(notes.features).toEqual([{ detail: 'First' }, { detail: 'Last' }]);
    expect(notes.fixes).toHaveLength(14);
    expect(notes.fixes[13]).toEqual({ detail: 'Change 14' });
    expect(notes.items).toEqual([notes.features[0], ...notes.fixes, notes.features[1]]);
    expect(notes.omittedCount).toBe(0);
  });

  it.each(['## 求解器更新', '### 求解器', '## Solver', '### Solver Updates'])(
    'keeps %s separate from client features and fixes',
    (heading) => {
      const notes = parseReleaseNotesMarkdown(
        heading + '\n- 修复接触\n## 客户端更新\n- 视口\n### 错误修复\n- 导出'
      );
      expect(notes.solver).toEqual([{ detail: '修复接触' }]);
      expect(notes.features).toEqual([{ detail: '视口' }]);
      expect(notes.fixes).toEqual([{ detail: '导出' }]);
      expect(notes.items).toEqual([...notes.solver, ...notes.features, ...notes.fixes]);
    }
  );

  it('classifies ungrouped fixes, removing labels but keeping verbs and bold leads', () => {
    const notes = parseReleaseNotesMarkdown(
      [
        '- 修复定位',
        '- 修正缩放',
        '- 解决崩溃',
        '- Fix imports',
        '- Fixed export',
        '- Bug 123',
        '- Hotfix: Playback',
        '- Resolve stalling',
        '- **Fix**: Zoom',
        '- Fix: **CAD**: Faster imports',
        '- **Fixed:** Startup',
        '- Bugle tool',
        '- **Editor**: New tabs',
      ].join('\n')
    );
    expect(notes.fixes).toEqual([
      { detail: '修复定位' },
      { detail: '修正缩放' },
      { detail: '解决崩溃' },
      { detail: 'Fix imports' },
      { detail: 'Fixed export' },
      { detail: 'Bug 123' },
      { detail: 'Playback' },
      { detail: 'Resolve stalling' },
      { detail: 'Zoom' },
      { lead: 'CAD', detail: 'Faster imports' },
      { detail: 'Startup' },
    ]);
    expect(notes.features).toEqual([
      { detail: 'Bugle tool' },
      { lead: 'Editor', detail: 'New tabs' },
    ]);
  });

  it('caps the combined list at 200 while ignoring fenced examples and headings', () => {
    const body = Array.from({ length: 202 }, (_, i) => '- Change ' + i).join('\n');
    const notes = parseReleaseNotesMarkdown('~~~\n## Fixes\n- example\n~~~\n' + body);
    expect(notes.items).toHaveLength(200);
    expect(notes.features[199]).toEqual({ detail: 'Change 199' });
    expect(notes.fixes).toEqual([]);
    expect(notes.omittedCount).toBe(2);
  });

  it('falls back to plain prose only when there is no list', () => {
    expect(parseReleaseNotesMarkdown('One paragraph\non two lines.\n\nMore.').intro).toBe(
      'One paragraph on two lines.'
    );
    expect(
      parseReleaseNotesMarkdown('## Overview\n\nFaster [exports](https://example.test).')
    ).toEqual({
      intro: 'Faster exports.',
      items: [],
      features: [],
      fixes: [],
      solver: [],
      omittedCount: 0,
    });
    expect(parseReleaseNotesMarkdown('<!-- draft -->\n#\nFull Changelog: URL')).toEqual({
      items: [],
      features: [],
      fixes: [],
      solver: [],
      omittedCount: 0,
    });
  });

  it('uses the display locale for relative dates and skips invalid timestamps', () => {
    const now = Date.parse('2026-12-20T11:00:00Z');
    expect(formatReleaseTime('2026-12-20T09:00:00Z', 'en', now)).toBe('2 hours ago');
    expect(formatReleaseTime('2026-12-20T09:00:00Z', 'zh-CN', now)).toContain('小时前');
    expect(formatReleaseTime('unknown', 'en', now)).toBe('');
    expect(formatReleaseTime(undefined, 'en', now)).toBe('');
  });
});

describe('stable release tags', () => {
  it('compares numeric components after stripping v/V and ignores build metadata', () => {
    expect(isNewerRelease(' V1.10.0 ', 'v1.9.99')).toBe(true);
    expect(isNewerRelease('v1.9.21+win64', '1.9.21')).toBe(false);
    expect(isNewerRelease('v1.8.30', 'V1.9.0')).toBe(false);
    expect(isNewerRelease('1.9.20', 'unknown')).toBe(false);
  });
  it.each(['', 'v', 'v1.2', '1.2.x', 'release-2.0.0', '1.2.3.4', '2.0.0-rc.1', '1.00.1'])(
    'rejects %s',
    (tag) => expect(releaseVersion(tag)).toBeNull()
  );
});
