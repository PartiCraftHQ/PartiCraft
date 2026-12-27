import { act, renderHook, waitFor } from '@testing-library/react';
import { beforeEach, describe, expect, it, vi } from 'vitest';
import { useReferenceAttachments } from './useReferenceAttachments';

const transport = vi.hoisted(() => ({ path: vi.fn() }));
vi.mock('../utils/fileAttachment', () => ({ getAttachmentPath: transport.path }));
const directory = '/project/shared-reference-owner';
const source = {
  id: 'original-native-reference',
  provider: 'native',
  label: '明确选择的原生对象',
  revision: 1,
  created_at: 1,
  document: 'Owned',
  object: 'Feature',
};
function publish(sessionId?: string | null, targetDirectory = directory, reference = source) {
  const detail =
    sessionId === undefined
      ? { directory: targetDirectory, references: [reference] }
      : { directory: targetDirectory, sessionId, references: [reference] };
  act(() => {
    window.dispatchEvent(new CustomEvent('particraft:native-geometry-reference', { detail }));
  });
}
beforeEach(() => {
  localStorage.clear();
  window.sessionStorage.clear();
  transport.path.mockReset().mockImplementation(async (file: File) => `/attachments/${file.name}`);
});

describe('native reference conversation ownership', () => {
  it('keeps only one card for a face despite new native selection IDs, and permits reuse after removing it', async () => {
    const hook = renderHook(() => useReferenceAttachments(directory, [], undefined, 'face-owner'));
    const face = { ...source, subelements: ['Face2'] };
    publish('face-owner', directory, face);
    publish('face-owner', directory, { ...face, id: 'another-native-click', created_at: 2 });
    await waitFor(() => expect(hook.result.current.files).toHaveLength(1));
    expect(transport.path).toHaveBeenCalledTimes(1);
    act(() => hook.result.current.remove(hook.result.current.files[0].id));
    publish('face-owner', directory, {
      ...face,
      id: 'new-reference-after-removing',
      created_at: 3,
    });
    await waitFor(() => expect(hook.result.current.files).toHaveLength(1));
    expect(transport.path).toHaveBeenCalledTimes(2);
  });
  it('persists per-reference instructions and retains edits made during submission', async () => {
    const first = renderHook(() =>
      useReferenceAttachments(directory, [], undefined, 'instruction-owner')
    );
    publish('instruction-owner');
    await waitFor(() => expect(first.result.current.files[0]?.isLoading).toBe(false));
    const id = first.result.current.files[0].id;
    act(() => first.result.current.setInstruction(id, '固定这个面'));
    first.unmount();
    const restored = renderHook(() =>
      useReferenceAttachments(directory, [], undefined, 'instruction-owner')
    );
    expect(restored.result.current.files[0].instruction).toBe('固定这个面');
    act(() => restored.result.current.setInstruction(id, '改为位移 2 mm'));
    act(() => restored.result.current.clear([id], { [id]: '固定这个面' }));
    expect(restored.result.current.files[0].instruction).toBe('改为位移 2 mm');
    act(() => restored.result.current.clear([id], { [id]: '改为位移 2 mm' }));
    expect(restored.result.current.files).toEqual([]);
  });
  it('delivers to exactly one matching conversation when another shares its project directory', async () => {
    const active = renderHook(() =>
      useReferenceAttachments(directory, [], undefined, 'native-active-A')
    );
    const background = renderHook(() =>
      useReferenceAttachments(directory, [], undefined, 'native-background-B')
    );
    publish('native-active-A');
    await waitFor(() => expect(active.result.current.files[0]?.isLoading).toBe(false));
    expect(active.result.current.files).toHaveLength(1);
    expect(background.result.current.files).toEqual([]);
    expect(transport.path).toHaveBeenCalledOnce();
    expect(JSON.parse(active.result.current.files[0].snapshot).reference).toEqual(source);
  });

  it('ignores an unscoped legacy event instead of broadcasting it to mounted conversations', async () => {
    const first = renderHook(() =>
      useReferenceAttachments(directory, [], undefined, 'native-legacy-A')
    );
    const second = renderHook(() =>
      useReferenceAttachments(directory, [], undefined, 'native-legacy-B')
    );
    publish();
    await act(async () => {});
    expect(first.result.current.files).toEqual([]);
    expect(second.result.current.files).toEqual([]);
    expect(transport.path).not.toHaveBeenCalled();
  });

  it('does not treat null ownership as permission to insert into an unbound composer', async () => {
    const unbound = renderHook(() => useReferenceAttachments(directory));
    publish(null);
    await act(async () => {});
    expect(unbound.result.current.files).toEqual([]);
    expect(transport.path).not.toHaveBeenCalled();
  });

  it('can deliver an explicitly owned reference to a legitimate background conversation', async () => {
    const foreground = renderHook(() =>
      useReferenceAttachments(directory, [], undefined, 'native-visible-A')
    );
    const background = renderHook(() =>
      useReferenceAttachments(directory, [], undefined, 'native-hidden-B')
    );
    publish('native-hidden-B');
    await waitFor(() => expect(background.result.current.files[0]?.isLoading).toBe(false));
    expect(background.result.current.files).toHaveLength(1);
    expect(foreground.result.current.files).toEqual([]);
    expect(transport.path).toHaveBeenCalledOnce();
  });

  it('requires both the explicit owner and project directory to match', async () => {
    const current = renderHook(() =>
      useReferenceAttachments(directory, [], undefined, 'native-project-owner')
    );
    publish('native-project-owner', '/project/other-owner');
    publish('unrelated-session');
    await act(async () => {});
    expect(current.result.current.files).toEqual([]);
    expect(transport.path).not.toHaveBeenCalled();
  });

  it('finishes old-owner attachment storage without inserting it into a new same-directory conversation', async () => {
    let finish!: (path: string) => void;
    transport.path.mockImplementationOnce(
      () =>
        new Promise<string>((resolve) => {
          finish = resolve;
        })
    );
    const current = renderHook(
      ({ sessionId }) => useReferenceAttachments(directory, [], undefined, sessionId),
      {
        initialProps: { sessionId: 'native-storage-owner-A' },
      }
    );
    publish('native-storage-owner-A');
    expect(transport.path).toHaveBeenCalledOnce();
    current.rerender({ sessionId: 'native-storage-owner-B' });
    const next = { ...source, id: 'new-owner-reference', label: '新会话对象' };
    publish('native-storage-owner-B', directory, next);
    await waitFor(() => expect(current.result.current.files[0]?.isLoading).toBe(false));
    await act(async () => {
      finish('/attachments/old-owner-exact.json');
    });
    expect(current.result.current.files).toHaveLength(1);
    expect(current.result.current.files[0].referenceId).toBe(next.id);
    current.rerender({ sessionId: 'native-storage-owner-A' });
    expect(current.result.current.files).toHaveLength(1);
    expect(current.result.current.files[0].referenceId).toBe(source.id);
    expect(current.result.current.files[0].path).toBe('/attachments/old-owner-exact.json');
  });
});
