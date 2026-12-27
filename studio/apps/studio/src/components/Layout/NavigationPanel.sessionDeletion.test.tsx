import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { act, cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react';
import { MemoryRouter, useLocation, useNavigate } from 'react-router';
import { AppEvents } from '../../constants/events';
import { acpChatSessionActions, acpChatSessionStore } from '../../acp/chatSessionStore';
import { chatDraftKey, clearSessionDrafts, writeChatDraft } from '../../utils/chatDraftStorage';
import { IntlTestWrapper } from '../../i18n/test-utils';
import { Navigation } from './NavigationPanel';

const mock = vi.hoisted(() => ({
  deleteSession: vi.fn(), cancelPermissions: vi.fn(), cancelElicitations: vi.fn(),
  toastError: vi.fn(), items: [] as Array<{id:string;name:string;workingDir:string;messageCount:number}>,
  deleted: new Set<string>(),
}));

vi.mock('../../acp/sessions', () => ({
  acpDeleteSession: mock.deleteSession,
  acpRenameSession: vi.fn(),
  acpListRecentSessions: vi.fn(async () => mock.items.filter((item) => !mock.deleted.has(item.id))),
  acpGetSessionListItem: vi.fn(async (id: string) => {
    const item = mock.items.find((entry) => entry.id === id && !mock.deleted.has(id));
    if (!item) throw new Error('Session no longer exists');
    return item;
  }),
}));
vi.mock('../../acp/permissionRequests', () => ({ cancelAcpPermissionRequestsForSession: mock.cancelPermissions }));
vi.mock('../../acp/elicitationRequests', () => ({ cancelAcpElicitationRequestsForSession: mock.cancelElicitations }));
vi.mock('../../contexts/ChatContext', () => ({useChatContext: () => ({chat:null})}));
vi.mock('./NavigationContext', () => ({useNavigationContext: () => ({isNavExpanded:true})}));
vi.mock('../ConfigContext', () => ({useConfig: () => ({extensionsList:[]})}));
vi.mock('../../projects/ProjectContext', () => ({useProject: () => ({
  projects:[],activeProject:null,selectProject:vi.fn(),refreshProjects:vi.fn(),
})}));
vi.mock('../../hooks/useNavigationItems', () => ({
  NAV_ITEMS:[],SETTINGS_NAV_ITEM:{id:'settings',path:'/settings',icon:()=>null},
  getNavItemLabel: () => 'Settings',
}));
vi.mock('../../jobs/useJobUpdates', () => ({useJobUpdates: () => ({active_count:0})}));
vi.mock('react-toastify', () => ({toast:{error:mock.toastError}}));

let sequence=0;
let target:string;
let other:string;
let deletedEvents:string[];
let navigateFromHarness: ReturnType<typeof useNavigate>;
const knownSessions=new Set<string>();
const directory='E:/owned-project';
const key=(id:string) => chatDraftKey({sessionId:id,directory},'text');
const onDeleted=(event:Event) => {
  const id=(event as CustomEvent<{sessionId:string}>).detail.sessionId;
  deletedEvents.push(id);
  // Real draft cleanup used by App's already-audited deletion listener. The
  // Navigation component must cause this only after backend acknowledgement.
  clearSessionDrafts(id);
};

function RouteProbe() {
  const location=useLocation();const navigate=useNavigate();
  navigateFromHarness=navigate;
  return <output data-testid="current-route">{location.pathname+location.search}</output>;
}

function mount(id=target) {
  return render(<MemoryRouter initialEntries={['/pair?resumeSessionId='+id]}>
    <Navigation/><RouteProbe/>
  </MemoryRouter>,{wrapper:IntlTestWrapper});
}

async function confirmTargetDeletion() {
  fireEvent.contextMenu(await screen.findByText('Delete target'));
  fireEvent.click(screen.getByRole('menuitem',{name:'Delete Chat'}));
  fireEvent.click(screen.getByRole('button',{name:'Confirm Delete'}));
}

function deferred() {
  let resolve!:()=>void;let reject!:(cause:Error)=>void;
  const promise=new Promise<void>((ok,fail)=>{resolve=ok;reject=fail;});
  return {promise,resolve,reject};
}

beforeEach(()=>{
  target=`delete-target-${++sequence}`;other=`keep-other-${sequence}`;
  mock.deleted.clear();mock.deleteSession.mockReset();mock.cancelPermissions.mockClear();
  mock.cancelElicitations.mockClear();mock.toastError.mockClear();
  mock.items=[{id:target,name:'Delete target',workingDir:directory,messageCount:2},
    {id:other,name:'Other session',workingDir:directory,messageCount:2}];
  mock.deleteSession.mockImplementation(async(id:string)=>{mock.deleted.add(id);});
  localStorage.clear();deletedEvents=[];
  window.addEventListener(AppEvents.SESSION_DELETED,onDeleted);
  for(const id of [target,other]) {
    knownSessions.add(id);
    acpChatSessionActions.setMessages(id,[{role:'user',created:0,metadata:{userVisible:true,agentVisible:true},content:[{type:'text',text:'existing history'}]}]);
    writeChatDraft(key(id),`retained draft ${id}`,(value)=>value);
  }
  vi.spyOn(console,'error').mockImplementation(()=>undefined);
});

afterEach(()=>{
  cleanup();window.removeEventListener(AppEvents.SESSION_DELETED,onDeleted);
  for(const id of knownSessions) acpChatSessionActions.deleteSnapshot(id);
  knownSessions.clear();vi.restoreAllMocks();
});

describe('sidebar session deletion through the real Navigation component',()=>{
  it('cleans the acknowledged session only and leaves its active route',async()=>{
    mount();await confirmTargetDeletion();
    await waitFor(()=>expect(deletedEvents).toEqual([target]));
    expect(mock.deleteSession).toHaveBeenCalledExactlyOnceWith(target);
    expect(acpChatSessionStore.getSnapshot(target)).toBeUndefined();
    expect(localStorage.getItem(key(target))).toBeNull();
    expect(mock.cancelPermissions).toHaveBeenCalledExactlyOnceWith(target);
    expect(mock.cancelElicitations).toHaveBeenCalledExactlyOnceWith(target);
    expect(acpChatSessionStore.getSnapshot(other)).toBeDefined();
    expect(localStorage.getItem(key(other))).not.toBeNull();
    await waitFor(()=>expect(screen.getByTestId('current-route')).toHaveTextContent(/^\/$/));
  });

  it('does not clean, notify or navigate before the real backend promise acknowledges deletion',async()=>{
    const pending=deferred();mock.deleteSession.mockImplementation(async(id:string)=>{
      await pending.promise;mock.deleted.add(id);
    });
    mount();await confirmTargetDeletion();
    expect(mock.deleteSession).toHaveBeenCalledExactlyOnceWith(target);
    expect(deletedEvents).toEqual([]);expect(acpChatSessionStore.getSnapshot(target)).toBeDefined();
    expect(localStorage.getItem(key(target))).not.toBeNull();
    expect(screen.getByTestId('current-route')).toHaveTextContent(target);
    await act(async()=>pending.resolve());
    await waitFor(()=>expect(deletedEvents).toEqual([target]));
  });

  it('preserves history, pending requests, draft and route when backend deletion rejects',async()=>{
    mock.deleteSession.mockRejectedValue(new Error('Permission denied'));
    mount();await confirmTargetDeletion();
    await waitFor(()=>expect(screen.getByRole('button',{name:'Confirm Delete'})).toBeEnabled());
    expect(deletedEvents).toEqual([]);expect(acpChatSessionStore.getSnapshot(target)).toBeDefined();
    expect(localStorage.getItem(key(target))).not.toBeNull();
    expect(mock.cancelPermissions).not.toHaveBeenCalled();expect(mock.cancelElicitations).not.toHaveBeenCalled();
    expect(screen.getByTestId('current-route')).toHaveTextContent(target);
    expect(mock.toastError).toHaveBeenCalledWith(expect.stringContaining('Permission denied'));
  });

  it('does not leave a different current session when deleting an inactive session',async()=>{
    mount(other);await confirmTargetDeletion();
    await waitFor(()=>expect(deletedEvents).toEqual([target]));
    expect(screen.getByTestId('current-route')).toHaveTextContent(other);
    expect(acpChatSessionStore.getSnapshot(other)).toBeDefined();
  });

  it('does not navigate away from a new session selected while deletion is pending',async()=>{
    const pending=deferred();mock.deleteSession.mockImplementation(async(id:string)=>{
      await pending.promise;mock.deleted.add(id);
    });
    mount();await confirmTargetDeletion();
    // Drive a real route transition (e.g. external navigation), rather than
    // pretending a user can click through the pending modal's inert backdrop.
    act(()=>navigateFromHarness('/pair?resumeSessionId='+other));
    expect(screen.getByTestId('current-route')).toHaveTextContent(other);
    await act(async()=>pending.resolve());
    await waitFor(()=>expect(deletedEvents).toEqual([target]));
    expect(screen.getByTestId('current-route')).toHaveTextContent(other);
  });

  it('leaves the target if the user navigates to it while its deletion is pending',async()=>{
    const pending=deferred();mock.deleteSession.mockImplementation(async(id:string)=>{
      await pending.promise;mock.deleted.add(id);
    });
    mount(other);await confirmTargetDeletion();
    act(()=>navigateFromHarness('/pair?resumeSessionId='+target));
    expect(screen.getByTestId('current-route')).toHaveTextContent(target);
    await act(async()=>pending.resolve());
    await waitFor(()=>expect(deletedEvents).toEqual([target]));
    expect(screen.getByTestId('current-route')).toHaveTextContent(/^\/$/);
  });
});
