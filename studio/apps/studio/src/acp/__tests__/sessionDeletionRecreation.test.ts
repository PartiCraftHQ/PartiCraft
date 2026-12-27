import { methods, type SessionInfo } from '@agentclientprotocol/sdk';
import { beforeEach, describe, expect, it, vi } from 'vitest';
import { getAcpClient } from '../acpConnection';
import { acpDeleteSession, acpNewSession } from '../sessions';
import { finalizeSessionDeletion, isConfirmedDeletedSession } from '../sessionDeletion';
import { AppEvents } from '../../constants/events';

vi.mock('../acpConnection',()=>({getAcpClient:vi.fn()}));
let sequence=0;
function backend(id:string) {
  const client={connection:{agent:{request:vi.fn().mockResolvedValue({})}},
    particraft:{sessionInfo_unstable:vi.fn().mockResolvedValue({session:{
      sessionId:id,cwd:'/tmp',title:'Actual new-session reply',_meta:{messageCount:0},
    } as SessionInfo})}};
  vi.mocked(getAcpClient).mockResolvedValue(client as unknown as Awaited<ReturnType<typeof getAcpClient>>);
  return client;
}
beforeEach(()=>vi.clearAllMocks());

describe('confirmed deletion and the actual ACP new-session acknowledgement',()=>{
  it('clears only the returned ID after a real new-session acknowledgement, never local events or a pending request',async()=>{
    const id=`acknowledged-recreation-${++sequence}`;const untouched=`deleted-other-${sequence}`;
    const client=backend(id);
    await acpDeleteSession(id);finalizeSessionDeletion(id);
    await acpDeleteSession(untouched);finalizeSessionDeletion(untouched);
    window.dispatchEvent(new CustomEvent(AppEvents.SESSION_CREATED,{detail:{session:{id}}}));
    expect(isConfirmedDeletedSession(id)).toBe(true);
    let acknowledge!:(value:{sessionId:string})=>void;
    const pending=new Promise<{sessionId:string}>((resolve)=>{acknowledge=resolve;});
    client.connection.agent.request.mockImplementation(()=>pending);
    const created=acpNewSession('/tmp',undefined);
    await Promise.resolve();
    expect(client.connection.agent.request).toHaveBeenLastCalledWith(methods.agent.session.new,expect.any(Object));
    expect(isConfirmedDeletedSession(id)).toBe(true);
    acknowledge({sessionId:id});
    await expect(created).resolves.toMatchObject({sessionId:id});
    expect(isConfirmedDeletedSession(id)).toBe(false);
    expect(isConfirmedDeletedSession(untouched)).toBe(true);
  });

  it('retains the confirmed deletion marker when the backend rejects recreation',async()=>{
    const id=`rejected-recreation-${++sequence}`;const client=backend(id);
    await acpDeleteSession(id);finalizeSessionDeletion(id);
    client.connection.agent.request.mockRejectedValue(new Error('New session rejected'));
    await expect(acpNewSession('/tmp',undefined)).rejects.toThrow('New session rejected');
    expect(isConfirmedDeletedSession(id)).toBe(true);
  });
});
