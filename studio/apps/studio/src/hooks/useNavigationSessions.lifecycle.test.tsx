import { act, cleanup, renderHook, waitFor } from '@testing-library/react';
import { methods, type SessionInfo } from '@agentclientprotocol/sdk';
import type { PropsWithChildren } from 'react';
import { MemoryRouter, useNavigate } from 'react-router';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { getAcpClient } from '../acp/acpConnection';
import { acpDeleteSession, acpNewSession } from '../acp/sessions';
import { finalizeSessionDeletion } from '../acp/sessionDeletion';
import { useNavigationSessions } from './useNavigationSessions';

vi.mock('../acp/acpConnection', () => ({ getAcpClient: vi.fn() }));
vi.mock('../contexts/ChatContext', () => ({ useChatContext: () => ({ chat: null }) }));

let sequence = 0;
let id: string;
let navigate: ReturnType<typeof useNavigate>;
function RouteControl() { navigate = useNavigate(); return null; }
function wrapper({ children }: PropsWithChildren) {
  return <MemoryRouter initialEntries={['/pair?resumeSessionId=' + id]}>
    {children}<RouteControl />
  </MemoryRouter>;
}
function deferred<T>() {
  let resolve!: (value: T) => void;
  let reject!: (reason: Error) => void;
  const promise = new Promise<T>((ok, fail) => { resolve = ok; reject = fail; });
  return { promise, resolve, reject };
}
function info(name: string): { session: SessionInfo } {
  return { session: { sessionId: id, cwd: 'E:/owned/' + name, title: name, _meta: { messageCount: 0 } } };
}
function backend() {
  const pending = deferred<ReturnType<typeof info>>();
  const client = {
    particraft: { sessionInfo_unstable: vi.fn().mockReturnValue(new Promise(() => {})) },
    connection: { agent: { request: vi.fn().mockImplementation(async (method: string) => {
      if (method === methods.agent.session.new) return { sessionId: id };
      if (method === methods.agent.session.list) return { sessions: [] };
      return {};
    }) } },
  };
  client.particraft.sessionInfo_unstable.mockReturnValueOnce(pending.promise);
  vi.mocked(getAcpClient).mockResolvedValue(
    client as unknown as Awaited<ReturnType<typeof getAcpClient>>
  );
  return { client, pending };
}
async function removeAcknowledgedSession() {
  await acpDeleteSession(id);
  act(() => finalizeSessionDeletion(id));
}

beforeEach(() => { id = `active-metadata-lifecycle-${++sequence}`; vi.clearAllMocks(); });
afterEach(() => { cleanup(); vi.restoreAllMocks(); });

describe('active navigation metadata lookup lifecycle', () => {
  it('keeps a pending lookup across empty refreshes until the active session appears in the list', async () => {
    const { client, pending } = backend();
    const log = vi.spyOn(console, 'error');
    const { result } = renderHook(() => useNavigationSessions(), { wrapper });
    await waitFor(() => expect(result.current.hasLoadedSessions).toBe(true));
    await act(async () => { await result.current.fetchSessions(); });
    expect(client.particraft.sessionInfo_unstable).toHaveBeenCalledExactlyOnceWith({ sessionId: id });

    client.connection.agent.request.mockResolvedValueOnce({ sessions: [info('listed').session] });
    await act(async () => { await result.current.fetchSessions(); });
    const error = new Error('Superseded lookup');
    await act(async () => { pending.reject(error); });
    expect(log).not.toHaveBeenCalledWith('Failed to fetch active session:', error);
    expect(result.current.recentSessions).toEqual([expect.objectContaining({ id, name: 'listed' })]);
  });

  it('does not start another lookup for the deleted ID while its old route is still committing', async () => {
    const { client } = backend();
    renderHook(() => useNavigationSessions(), { wrapper });
    await waitFor(() => expect(client.particraft.sessionInfo_unstable).toHaveBeenCalledOnce());
    await removeAcknowledgedSession();
    await act(async () => {});
    expect(client.particraft.sessionInfo_unstable).toHaveBeenCalledOnce();
  });

  it('does not report Resource not found when a deleted lookup rejects after ID recreation', async () => {
    const { client, pending } = backend();
    const error = new Error('Resource not found'); const log = vi.spyOn(console, 'error');
    renderHook(() => useNavigationSessions(), { wrapper });
    await waitFor(() => expect(client.particraft.sessionInfo_unstable).toHaveBeenCalledOnce());
    await removeAcknowledgedSession();
    client.particraft.sessionInfo_unstable.mockResolvedValueOnce(info('new identity'));
    await act(async () => { await acpNewSession('E:/project', undefined); });
    await act(async () => { pending.reject(error); });
    expect(log).not.toHaveBeenCalledWith('Failed to fetch active session:', error);
  });

  it('does not reinsert old metadata after a new ACK has reused the session ID', async () => {
    const { client, pending } = backend();
    const { result } = renderHook(() => useNavigationSessions(), { wrapper });
    await waitFor(() => expect(client.particraft.sessionInfo_unstable).toHaveBeenCalledOnce());
    await removeAcknowledgedSession();
    client.particraft.sessionInfo_unstable.mockResolvedValueOnce(info('new identity'));
    await act(async () => { await acpNewSession('E:/project', undefined); });
    await act(async () => { pending.resolve(info('deleted old identity')); });
    expect(result.current.recentSessions).toEqual([]);
  });

  it('still reports a genuine active lookup failure without muting its error', async () => {
    const { client, pending } = backend();
    const error = new Error('Current session service unavailable'); const log = vi.spyOn(console, 'error');
    renderHook(() => useNavigationSessions(), { wrapper });
    await waitFor(() => expect(client.particraft.sessionInfo_unstable).toHaveBeenCalledOnce());
    await act(async () => { pending.reject(error); });
    expect(log).toHaveBeenCalledExactlyOnceWith('Failed to fetch active session:', error);
  });

  it('still adds metadata returned for the current active lifecycle', async () => {
    const { client, pending } = backend();
    const { result } = renderHook(() => useNavigationSessions(), { wrapper });
    await waitFor(() => expect(client.particraft.sessionInfo_unstable).toHaveBeenCalledOnce());
    await act(async () => { pending.resolve(info('actual active identity')); });
    expect(result.current.recentSessions).toEqual([expect.objectContaining({ id, name: 'actual active identity' })]);
  });

  it.each(['navigate', 'unmount'])('does not report an obsolete lookup failure after %s', async (reason) => {
    const { client, pending } = backend();
    const error = new Error('Old route no longer exists'); const log = vi.spyOn(console, 'error');
    const hook = renderHook(() => useNavigationSessions(), { wrapper });
    await waitFor(() => expect(client.particraft.sessionInfo_unstable).toHaveBeenCalledOnce());
    if (reason === 'navigate') act(() => navigate('/'));
    else hook.unmount();
    await act(async () => { pending.reject(error); });
    expect(log).not.toHaveBeenCalledWith('Failed to fetch active session:', error);
  });

  it('keeps a failed-delete lifecycle eligible for its actual metadata error', async () => {
    const { client, pending } = backend();
    const error = new Error('Actual metadata failure'); const log = vi.spyOn(console, 'error');
    renderHook(() => useNavigationSessions(), { wrapper });
    await waitFor(() => expect(client.particraft.sessionInfo_unstable).toHaveBeenCalledOnce());
    client.connection.agent.request.mockRejectedValueOnce(new Error('Deletion rejected'));
    await expect(acpDeleteSession(id)).rejects.toThrow('Deletion rejected');
    await act(async () => { pending.reject(error); });
    expect(log).toHaveBeenCalledExactlyOnceWith('Failed to fetch active session:', error);
  });

  it('retries active metadata lookup on the next list refresh after a transient lookup failure', async () => {
    const { client, pending } = backend();
    const error = new Error('Transient backend warmup failure');
    const log = vi.spyOn(console, 'error');
    const { result } = renderHook(() => useNavigationSessions(), { wrapper });
    await waitFor(() => expect(result.current.hasLoadedSessions).toBe(true));
    expect(client.particraft.sessionInfo_unstable).toHaveBeenCalledOnce();

    await act(async () => { pending.reject(error); });
    expect(log).toHaveBeenCalledExactlyOnceWith('Failed to fetch active session:', error);
    expect(result.current.recentSessions).toEqual([]);

    client.particraft.sessionInfo_unstable.mockResolvedValueOnce(info('recovered after refresh'));
    await act(async () => { await result.current.fetchSessions(); });
    await waitFor(() =>
      expect(result.current.recentSessions).toEqual([
        expect.objectContaining({ id, name: 'recovered after refresh' }),
      ])
    );
    expect(client.particraft.sessionInfo_unstable).toHaveBeenCalledTimes(2);
  });
});
