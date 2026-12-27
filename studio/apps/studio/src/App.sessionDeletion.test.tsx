import React from 'react';
import { act, cleanup, render, screen, waitFor } from '@testing-library/react';
import { MemoryRouter, Outlet, useLocation, useNavigate } from 'react-router';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { AppInner } from './App';
import ChatSessionsContainer from './components/ChatSessionsContainer';
import { IntlTestWrapper } from './i18n/test-utils';
import { acpDeleteSession } from './acp/sessions';
import { finalizeSessionDeletion } from './acp/sessionDeletion';
import { AppEvents } from './constants/events';
import { chatDraftKey, writeChatDraft } from './utils/chatDraftStorage';

const mock=vi.hoisted(()=>({
  deleteSession:vi.fn(),listSessions:vi.fn(),recover:undefined as ((value:boolean)=>void)|undefined,
  restoreSession:vi.fn().mockResolvedValue(undefined),
}));
vi.mock('./acp/sessions',()=>({acpListSessions:mock.listSessions,acpDeleteSession:mock.deleteSession}));
vi.mock('./sessions',()=>({createSession:vi.fn()}));
vi.mock('./acp/acpConnection',()=>({
  reconnectAcpAfterSystemResume:vi.fn(),
  subscribeToAcpRecovery:(listener:(value:boolean)=>void)=>{mock.recover=listener;return()=>undefined;},
}));
vi.mock('./acp/chatSessionController',()=>({acpChatSessionController:{restoreSession:mock.restoreSession}}));
vi.mock('./components/ConfigContext',()=>({useConfig:()=>({extensionsList:[],addExtension:vi.fn()})}));
vi.mock('./components/onboarding/OnboardingGuard',()=>({default:({children}:{children:React.ReactNode})=><>{children}</>}));
vi.mock('./components/ExtensionInstallModal',()=>({ExtensionInstallModal:()=>null}));
vi.mock('./components/RecipeParamsModalContainer',()=>({default:()=>null}));
vi.mock('./components/RecipeConsentModalContainer',()=>({default:()=>null}));
vi.mock('./components/Hub',()=>({default:()=> <div>Actual Hub route</div>}));
vi.mock('./utils/platform_events',()=>({registerPlatformEventHandlers:()=>()=>undefined}));
vi.mock('./hooks/useAnalytics',()=>({usePageViewTracking:()=>undefined}));
vi.mock('react-toastify',()=>({ToastContainer:()=>null,toast:{error:vi.fn()}}));
vi.mock('./components/BaseChat',()=>({default:({sessionId}:{sessionId:string})=>(
  <textarea data-testid={'leaf-composer-'+sessionId} defaultValue={'retained '+sessionId}/>
)}));

let navigateFromHarness:ReturnType<typeof useNavigate>;
// Keep actual AppInner, PairRouteWrapper and ChatSessionsContainer. Mock only
// presentation chrome/leaf chat and the ACP boundary, never their state logic.
vi.mock('./components/Layout/AppLayout',()=>({AppLayout:({activeSessions}:{
  activeSessions:Array<{sessionId:string}>;
})=>{
  const location=useLocation();navigateFromHarness=useNavigate();
  return <><Outlet/><output data-testid="actual-active-sessions">{JSON.stringify(activeSessions.map(s=>s.sessionId))}</output>
    <output data-testid="actual-route">{location.pathname+location.search}</output>
    <ChatSessionsContainer activeSessions={activeSessions} setChat={vi.fn()}/></>;
}}));

let sequence=0;
const fresh=(label:string)=>`actual-App-${label}-${++sequence}`;
const add=(id:string)=>window.dispatchEvent(new CustomEvent(AppEvents.ADD_ACTIVE_SESSION,{detail:{sessionId:id}}));

function mountApp(id?:string) {
  return render(<MemoryRouter initialEntries={[id?'/pair?resumeSessionId='+id:'/']}><AppInner/></MemoryRouter>,{wrapper:IntlTestWrapper});
}

beforeEach(()=>{
  window.electron.reactReady=vi.fn();
  localStorage.clear();mock.deleteSession.mockReset().mockResolvedValue(undefined);
  mock.listSessions.mockReset().mockResolvedValue({sessions:[],nextCursor:null});
  mock.restoreSession.mockClear();mock.recover=undefined;
});
afterEach(()=>cleanup());

describe('confirmed session deletion against actual App/container restoration',()=>{
  it('does not revive a deleted host through stale PairRouteWrapper or later ADD_ACTIVE_SESSION',async()=>{
    const id=fresh('stale');const other=fresh('normal');const {container}=mountApp(id);
    await screen.findByTestId('leaf-composer-'+id);
    await act(async()=>{await acpDeleteSession(id);finalizeSessionDeletion(id);});
    await waitFor(()=>expect(container.querySelector('[data-session-id="'+id+'"]')).toBeNull());
    expect(screen.getByTestId('actual-active-sessions')).not.toHaveTextContent(id);
    act(()=>add(id));
    expect(container.querySelector('[data-session-id="'+id+'"]')).toBeNull();
    act(()=>navigateFromHarness('/pair?resumeSessionId='+other));
    expect(await screen.findByTestId('leaf-composer-'+other)).toBeVisible();
    expect(container.querySelector('[data-session-id="'+id+'"]')).toBeNull();
  });

  it('ignores stale deleted IDs in container fallback, cached props and ACP recovery',async()=>{
    const id=fresh('fallback');const other=fresh('other');
    await acpDeleteSession(id);finalizeSessionDeletion(id);
    const {container}=render(<MemoryRouter initialEntries={['/pair?resumeSessionId='+id]}>
      <ChatSessionsContainer activeSessions={[{sessionId:id},{sessionId:other}]} setChat={vi.fn()}/>
    </MemoryRouter>,{wrapper:IntlTestWrapper});
    expect(container.querySelector('[data-session-id="'+id+'"]')).toBeNull();
    expect(screen.getByTestId('leaf-composer-'+other)).toBeInTheDocument();
    act(()=>mock.recover?.(false));
    expect(mock.restoreSession).not.toHaveBeenCalledWith(id);
    expect(mock.restoreSession).toHaveBeenCalledWith(other);
  });

  it('does not treat an ordinary SESSION_CREATED or ADD event as backend recreation',async()=>{
    const id=fresh('false-create');const {container}=mountApp(id);
    await screen.findByTestId('leaf-composer-'+id);
    await act(async()=>{await acpDeleteSession(id);finalizeSessionDeletion(id);});
    act(()=>{
      window.dispatchEvent(new CustomEvent(AppEvents.SESSION_CREATED,{detail:{session:{id}}}));
      add(id);
    });
    await waitFor(()=>expect(container.querySelector('[data-session-id="'+id+'"]')).toBeNull());
  });

  it('keeps an unnamed zero-message session on App startup without automatically deleting assets or draft',async()=>{
    const id=fresh('unsent');const directory='E:/actual-owned-project';
    const key=chatDraftKey({sessionId:id,directory},'text');
    writeChatDraft(key,'Unsent user draft, not an empty abandoned session',(value)=>value);
    const before=localStorage.getItem(key);
    mock.listSessions.mockResolvedValue({sessions:[{id,messageCount:0,userSetName:false,hasRecipe:false}],nextCursor:null});
    mountApp();await screen.findByText('Actual Hub route');
    await act(async()=>{await Promise.resolve();});
    expect(mock.deleteSession).not.toHaveBeenCalled();
    expect(localStorage.getItem(key)).toBe(before);
  });

  it('retains ordinary sessions across navigation when neither was confirmed deleted',async()=>{
    const first=fresh('first');const second=fresh('second');const {container}=mountApp(first);
    const original=await screen.findByTestId('leaf-composer-'+first);
    act(()=>navigateFromHarness('/pair?resumeSessionId='+second));
    expect(await screen.findByTestId('leaf-composer-'+second)).toBeVisible();
    expect(screen.getByTestId('leaf-composer-'+first)).toBe(original);
    expect(container.querySelector('[data-session-id="'+first+'"]')).toHaveClass('hidden');
  });
});
