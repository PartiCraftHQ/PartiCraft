import { describe, expect, it } from 'vitest';
import {
  legacyReferencePresentation,
  nativeReferenceAttachment,
  nativeReferenceLabel,
  formatReferenceInstructions,
  referenceFilePresentation,
  restoreMessageAttachments,
  surfaceReferenceAttachment,
  textReferenceAttachment,
} from './referenceAttachments';

describe('reference attachments and presentation', () => {
  it('retains exact CAD object, face and source metadata in nonempty JSON', () => {
    const reference = {
      id: 'ref',
      provider: 'native',
      label: '主体/孔',
      revision: 8,
      created_at: 1,
      document: '真实文档',
      object: 'Pocket',
      subelements: ['Face7'],
      source_path: 'models/真实.step',
    };
    const before = JSON.stringify(reference);
    const attachment = nativeReferenceAttachment('/real/project', reference);
    expect(attachment.name).toBe('主体_孔 · Face7.模型引用.json');
    expect(JSON.parse(attachment.content)).toEqual({
      schema: 'particraft.conversation-reference/1',
      directory: '/real/project',
      kind: 'native',
      reference,
    });
    expect(JSON.stringify(reference)).toBe(before);
  });
  it('distinguishes selected faces without relabeling objects or duplicating native face labels', () => {
    const face = {
      id: 'a',
      provider: 'native',
      label: '底板',
      revision: 1,
      created_at: 0,
      document: 'D',
      object: 'Box',
      source_path: 'model.step',
      subelements: ['Face2'],
    };
    expect(nativeReferenceLabel(face)).toBe('底板 · Face2');
    expect(nativeReferenceLabel({ ...face, subelements: ['Face3'] })).toBe('底板 · Face3');
    expect(nativeReferenceLabel({ ...face, label: '底板 · Face2' })).toBe('底板 · Face2');
    expect(nativeReferenceLabel({ ...face, label: '底板 · Face20' })).toBe('底板 · Face20 · Face2');
    expect(
      nativeReferenceAttachment('/project', { ...face, label: '复杂零件'.repeat(40) }).name
    ).toMatch(/ · Face2\.模型引用\.json$/);
    expect(face.label).toBe('底板');
  });
  it('binds different instructions to exact files even when their display names match', () => {
    const body = formatReferenceInstructions(
      [
        { name: '底板.模型引用.json', path: '/first/ref.json', instruction: '固定这个面' },
        { name: '底板.模型引用.json', path: '/second/ref.json', instruction: '施加 20 N' },
        { name: '失败.模型引用.json', path: '/failed.json', instruction: '不应发送', error: 'bad' },
      ],
      '逐项要求'
    );
    expect(body.text).toContain('固定这个面\n"/first/ref.json"');
    expect(body.text).toContain('施加 20 N\n"/second/ref.json"');
    expect(body.text).not.toContain('不应发送');
    expect([...body.paths]).toEqual(['/first/ref.json', '/second/ref.json']);
    expect(formatReferenceInstructions([], '逐项要求').text).toBe('');
  });
  it('preserves legacy workflow surface identity as an actual reference file', () => {
    const reference = {
      id: 'surface1',
      geometryId: 'geometry1',
      regionId: 'region1',
      label: '选中的面',
    };
    const file = surfaceReferenceAttachment('/project', reference);
    expect(JSON.parse(file.content).reference).toEqual(reference);
    expect(referenceFilePresentation(file.name)).toEqual({ label: '选中的面', kind: '表面引用' });
    expect(referenceFilePresentation('普通.json')).toBeNull();
  });
  it('renders recognized old reference prose as cards without modifying its stored text', () => {
    const raw = '原始草稿\n引用模型中的 孔的所选部分：增大孔径\n引用结果中的 水体：';
    expect(legacyReferencePresentation(raw)).toEqual({
      body: '原始草稿\n增大孔径',
      references: [
        { label: '孔的所选部分', kind: '模型引用', prefix: '引用模型中的 孔的所选部分：' },
        { label: '水体', kind: '结果引用', prefix: '引用结果中的 水体：' },
      ],
    });
    expect(raw).toBe('原始草稿\n引用模型中的 孔的所选部分：增大孔径\n引用结果中的 水体：');
    expect(legacyReferencePresentation('这是引用模型中的内容说明。').references).toEqual([]);
    expect(legacyReferencePresentation('```text\n引用模型中的 仅是例子：\n```').references).toEqual(
      []
    );
  });
  it('keeps source attachment paths when the editable user body changes', () => {
    expect(restoreMessageAttachments('新问题', [{ path: 'E:/项目 空间/水体.结果引用.json' }])).toBe(
      '新问题 "E:/项目 空间/水体.结果引用.json"'
    );
  });
  it('keeps the captured legacy prefix verbatim when the user edits their own body', () => {
    const result = legacyReferencePresentation('引用工程中的  原标识 与空格 ：请检查');
    expect(restoreMessageAttachments('改为检查', [], result.references)).toBe(
      '改为检查\n引用工程中的  原标识 与空格 ：'
    );
  });
  it('makes device-like native labels safe without changing their reference identity', () => {
    for (const label of ['CON', 'con', 'PrN', 'AUX', 'NUL', 'COM1', 'lPt9', 'NUL.part', 'COM¹']) {
      const reference = {
        id: 'original',
        provider: 'native',
        label,
        revision: 4,
        created_at: 1,
        document: 'Document',
        object: 'Feature',
        source_path: 'models/source.step',
      };
      const file = nativeReferenceAttachment('/project', reference);
      expect(file.name).toBe(`_${label}.模型引用.json`);
      expect(JSON.parse(file.content).reference).toEqual(reference);
    }
  });
  it('uses the same safe file naming for surface and selected-text references', () => {
    const reference = {
      id: 'original',
      geometryId: 'geometry',
      regionId: 'Face1',
      label: 'COM1.part',
    };
    const surface = surfaceReferenceAttachment('/project', reference);
    expect(surface.name).toBe('_COM1.part.表面引用.json');
    expect(JSON.parse(surface.content).reference).toEqual(reference);
    const text = textReferenceAttachment('/project', 'NUL');
    expect(text.name).toBe('_NUL.文本引用.json');
    expect(JSON.parse(text.content).text).toBe('NUL');
  });
  it('retains existing punctuation sanitization and bounds long Unicode file names', () => {
    const text = '坡面😀'.repeat(80) + '/孔';
    const file = textReferenceAttachment('/project', text);
    expect(Array.from(file.name).length).toBeLessThanOrEqual(80 + '.文本引用.json'.length);
    expect(JSON.parse(file.content).text).toBe(text);
    expect(textReferenceAttachment('/project', '主体/孔:<面>|?*').name).toBe(
      '主体_孔__面____.文本引用.json'
    );
    expect(textReferenceAttachment('/project', 'COM10').name).toBe('COM10.文本引用.json');
  });
});
