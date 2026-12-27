import { verifiedImage } from './evidenceImage';
import { spawn } from 'node:child_process';
import { delimiter, resolve } from 'node:path';
import { createInterface } from 'node:readline';
import { once } from 'node:events';
import { expect, it, vi } from 'vitest';
import { fireEvent, render, screen, cleanup } from '@testing-library/react';
import { IntlTestWrapper } from '../i18n/test-utils';
import { connectPartiCraftAcpClient, type PartiCraftAcpCallbacks } from '../acp/agentAcpClient';
import {
  evidenceConnection,
  selectEvidence,
  openEvidence,
  readEvidence,
  available,
} from '../acp/evidence';
import { acpChatSessionActions, acpChatSessionStore } from '../acp/chatSessionStore';
import ToolCallWithResponse from './ToolCallWithResponse';

// Pipe JSON-RPC through an authenticated loopback socket in the host's isolated test fixture.
const bridge = String.raw`
from test_desktop import DesktopTest, connect, SessionStore
from particraft_agent.agent import Agent,Session
from particraft_agent.state_ledger import receipt,dump
from particraft_agent.context_compiler import compile_context
import json,sys,unittest,random,io,base64,hashlib
from PIL import Image
images=[]
expected=[]
for n in [520,640]:
 b=io.BytesIO()
 Image.frombytes("RGB",(n,n),random.Random(42).randbytes(n*n*3)).save(b,"PNG")
 images.append(dict(mimeType="image/png",data=base64.b64encode(b.getvalue()).decode()))
 expected.append(hashlib.sha256(b.getvalue()).hexdigest())
class Bridge(DesktopTest):
 async def runTest(t):
  store=SessionStore(t.state_dir)
  for sid in ['A','B']:
   s=Session(sid,cwd=str(t.directory),messages=[dict(role='assistant',content='',tool_calls=[dict(id='t',type='function',function=dict(name='run_python',arguments=dump(dict(script='print(1234)'))))]),dict(role='tool',tool_call_id='t',content='汉𠀀文界'*100000,_images=[dict(mimeType='image/png',data='iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mNk+A8AAQUBAScY42YAAAAASUVORK5CYII=',caption='A'*5000),*images])])
   store.write(sid,0,Agent.record(s))
  before=store.read('A')
  def context():
   s=Session(**store.read('A')[1])
   s.messages.append(dict(role='user',content='next'))
   return dump(compile_context(s))
  prompt=context()
  import asyncio
  from unittest.mock import patch
  spawn=asyncio.create_subprocess_exec
  async def guarded(*args,**kwargs):
   code='''import runpy,os
from particraft_agent.agent import Agent
async def forbidden(*args,**kwargs): os._exit(91)
Agent._run_model=Agent._model_rounds=forbidden
runpy.run_module("particraft_agent",run_name="__main__")
'''
   return await spawn(*args[:2],'-c',code,*args[4:],**kwargs)
  with patch.object(asyncio,'create_subprocess_exec',guarded):
   url,proc=await t.start()
  async with connect(url,origin='null') as ws:
   print(json.dumps(dict(expected=expected,cwd=str(t.directory),raw=receipt(Session(**before[1]),1))),flush=True)
   for line in sys.stdin:
    await ws.send(line)
    while True:
     reply=await ws.recv()
     print(reply,flush=True)
     if 'id' in json.loads(reply):break
  await t.stop(proc)
  assert before==store.read('A') and context()==prompt
result = unittest.TestResult()
Bridge().run(result)
if not result.wasSuccessful():
 raise RuntimeError("Desktop evidence or history assertion failed")
`;

it('reads only requested Unicode pages over desktop ACP and drops stale grants', async () => {
  const root = resolve('../../services/particraft-agent');
  const child = spawn('python', ['-B', '-u', '-c', bridge], {
    windowsHide: true,
    env: {
      ...process.env,
      PYTHONUTF8: '1',
      PYTHONPATH: [root + '/src', root + '/tests'].join(delimiter),
    },
  });
  child.stderr.pipe(process.stderr);
  const exit = once(child, 'exit');
  const lines = createInterface({ input: child.stdout });
  const methods: string[] = [];
  let hold: ((deliver: () => void) => void) | undefined;
  let sid = 'A';
  const old = window.electron;
  try {
    const [line] = await Promise.race([
      once(lines, 'line'),
      exit.then(() => {
        throw new Error('Desktop fixture exited');
      }),
    ]);
    const { cwd, raw, expected } = JSON.parse(line);
    const client = connectPartiCraftAcpClient(
      {
        readable: new ReadableStream({
          start(controller) {
            lines.on('line', (line) => {
              const deliver = () => controller.enqueue(JSON.parse(line));
              if (hold) hold(deliver);
              else deliver();
            });
          },
        }),
        writable: new WritableStream({
          write(msg) {
            if ('method' in msg) methods.push(msg.method);
            child.stdin.write(JSON.stringify(msg) + '\n');
          },
        }),
      },
      {} as PartiCraftAcpCallbacks
    );
    window.electron = {
      ...old,
      projects: {
        ...old?.projects,
        resolve: vi.fn(async () => ({ sessionId: sid })),
      } as unknown as typeof old.projects,
    };
    const rpc = client.connection.agent;
    await rpc.request('initialize', { protocolVersion: 1, clientCapabilities: {} });
    evidenceConnection(client);
    const bind = async (id: string) => {
      sid = id;
      selectEvidence(id);
      const reply = await openEvidence(client, id, cwd, (_meta) =>
        rpc.request<{ _meta?: Record<string, unknown> }>('session/resume', {
          sessionId: id,
          cwd,
          mcpServers: [],
          _meta,
        })
      );
      expect(reply._meta?.evidenceLease).toBeUndefined();
      expect(available(id)).toBe(true);
    };
    await bind('A');
    acpChatSessionActions.applyAcpSessionNotification({
      sessionId: 'A',
      update: {
        sessionUpdate: 'tool_call',
        toolCallId: 't',
        title: 'Run script',
        status: 'in_progress',
        rawInput: {},
      },
    });
    const { messages } = acpChatSessionActions.applyAcpSessionNotification({
      sessionId: 'A',
      update: {
        sessionUpdate: 'tool_call_update',
        toolCallId: 't',
        status: 'completed',
        rawOutput: raw,
      },
    });
    const original = JSON.stringify(messages);
    const result = messages.flatMap((m) => m.content).find((c) => c.type === 'toolResponse');
    const request = messages.flatMap((m) => m.content).find((c) => c.type === 'toolRequest');
    if (!request || !result) throw new Error('Missing receipt');
    const onParentClick = vi.fn();
    const step = (presentation: 'record' | 'all') => (
      <IntlTestWrapper>
        <div onClick={onParentClick}>
          <ToolCallWithResponse
            sessionId="A"
            presentation={presentation}
            toolRequest={request}
            toolResponse={result}
            isCancelledMessage={false}
            isPendingApproval={false}
          />
        </div>
      </IntlTestWrapper>
    );
    const { container, rerender } = render(step('record'));
    const trigger = container.querySelector('.pc-work-tool-trigger')!;
    expect(container.querySelector('.pc-work-evidence')).toBeNull();
    fireEvent.click(trigger);
    onParentClick.mockClear();
    const details = screen.getByTestId('tool-readable-details');
    const log = screen.getByRole('button', { name: 'Task log' });
    expect(details).toContainElement(log);
    expect(details).toContainElement(screen.getByRole('button', { name: 'Script' }));
    expect(log).toHaveAttribute('aria-expanded', 'false');
    const elapsed = [];
    for (let i = 0; i < 5; i++) {
      const start = globalThis.performance.now();
      fireEvent.click(screen.getByText(i ? 'Next page' : /Task log/));
      if (!i) expect(onParentClick).not.toHaveBeenCalled();
      await screen.findByText('Next page', {}, { timeout: 10000 });
      elapsed.push(Math.round(globalThis.performance.now() - start));
      expect(container.querySelector('pre')?.textContent === '汉𠀀文界'.repeat(1024)).toBe(true);
    }
    expect(log).toHaveAttribute('aria-expanded', 'true');
    expect(trigger).toHaveAttribute('aria-expanded', 'true');
    const payload = document.getElementById(log.getAttribute('aria-controls')!);
    expect(payload).toContainElement(container.querySelector('pre'));
    expect(details).toContainElement(payload);
    process.stdout.write(
      '400000 code points, page click to render ms ' + JSON.stringify(elapsed) + '\n'
    );
    expect(JSON.stringify(acpChatSessionStore.getSnapshot('A')?.messages) === original).toBe(true);
    expect(methods.slice(2)).toEqual(Array(5).fill('_particraft/session/read-evidence'));
    fireEvent.click(screen.getByText(/Collapse/));
    expect(container.querySelector('pre')).toBeNull();
    const revoke = vi.fn();
    const create = vi.fn((_blob: Blob) => 'blob:test');
    vi.stubGlobal(
      'URL',
      class extends URL {
        static createObjectURL = create;
        static revokeObjectURL = revoke;
      }
    );
    vi.stubGlobal('createImageBitmap', async (blob: Blob) => {
      const view = new DataView(await blob.arrayBuffer());
      return { width: view.getUint32(16), height: view.getUint32(20), close: vi.fn() };
    });
    fireEvent.click(screen.getByText(/Preview/));
    expect(container.querySelector('img')).toBeNull();
    await screen.findByRole('img');
    expect(methods.length).toBe(8);
    fireEvent.click(screen.getByText(/Collapse/));
    expect(revoke).toHaveBeenCalledTimes(1);
    const originals = () => screen.getAllByText(/View original/);
    fireEvent.click(originals()[0]);
    fireEvent.click(screen.getByText(/Cancel/));
    for (const [i, size] of [812343, 1230484].entries()) {
      const now = globalThis.performance.now();
      fireEvent.click(originals()[i]);
      await screen.findByRole('img', {}, { timeout: 15000 });
      const ms = Math.round(globalThis.performance.now() - now);
      const blob = create.mock.calls.at(-1)![0];
      expect(blob.size).toBe(size);
      expect(
        Buffer.from(await globalThis.crypto.subtle.digest('SHA-256', await blob.arrayBuffer())).toString('hex')
      ).toBe(expected[i]);
      process.stdout.write(JSON.stringify({ size, ms, sha256: expected[i] }) + '\n');
      if (!i) fireEvent.click(screen.getByText(/Collapse/));
    }
    expect(JSON.stringify(acpChatSessionStore.getSnapshot('A')?.messages) === original).toBe(true);
    fireEvent.click(screen.getByText(/Script/));
    await screen.findByText('print(1234)');
    expect(container.querySelector('img')).toBeNull();
    expect(revoke).toHaveBeenCalledTimes(3);
    fireEvent.click(trigger);
    expect(container.querySelector('.pc-work-evidence')).toBeNull();
    rerender(step('all'));
    expect(container.querySelector('.pc-work-evidence')).toBeNull();
    fireEvent.click(trigger);
    fireEvent.click(screen.getByRole('button', { name: 'Script' }));
    expect(await screen.findByText('print(1234)')).toBeVisible();
    cleanup();
    const read = () => readEvidence(sid, raw.refs[0].handle, 'task_log', 0, () => true);
    const delayed = new Promise<() => void>((resolve) => {
      hold = resolve;
    });
    const pending = read();
    const deliver = await delayed;
    hold = undefined;
    const switched = bind('B');
    deliver();
    await switched;
    expect(await pending).toBeUndefined();
    await expect(read()).rejects.toThrow();
    await bind('A');
    await rpc.request('session/close', { sessionId: 'A' });
    expect(await read()).toBeUndefined();
    expect(available('A')).toBe(false);
    expect(methods).not.toContain('session/prompt');
    client.connection.close();
  } finally {
    vi.unstubAllGlobals();
    cleanup();
    acpChatSessionActions.deleteSnapshot('A');
    evidenceConnection();
    window.electron = old;
    child.stdin.end();
    expect((await exit)[0]).toBe(0);
  }
}, 60000);

it('checks integrity, MIME, base64 and dimensions before decode even above the host cache budget', async () => {
  const data =
    'iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mNk+A8AAQUBAScY42YAAAAASUVORK5CYII=';
  const check = async (
    payload: string,
    mimeType = 'image/png',
    caption = '',
    badHash = false,
    delta = 0
  ) => {
    const text = JSON.stringify({ data: payload, mimeType, caption });
    const hash = Buffer.from(
      await globalThis.crypto.subtle.digest('SHA-256', new TextEncoder().encode(text))
    ).toString('hex');
    return verifiedImage(
      text,
      { handle: '/' + (badHash ? '0' : hash), byte_length: text.length + delta },
      () => true
    );
  };
  const close = vi.fn();
  const decode = vi.fn(async () => ({ width: 1, height: 1, close }));
  vi.stubGlobal('createImageBitmap', decode);
  try {
    await expect(check(data, 'image/jpeg')).rejects.toThrow();
    await expect(check(data + '!')).rejects.toThrow();
    await expect(check(data, undefined, '', true)).rejects.toThrow();
    await expect(check(data, undefined, '', false, 1)).rejects.toThrow();
    const oversized = Buffer.from(data, 'base64');
    oversized.writeUInt32BE(100000, 16);
    await expect(check(oversized.toString('base64'))).rejects.toThrow();
    expect(decode).not.toHaveBeenCalled();
    await expect(check(data, undefined, 'x'.repeat(16 * 1024 * 1024))).resolves.toHaveProperty(
      'type',
      'image/png'
    );
    expect(close).toHaveBeenCalledOnce();
    decode.mockRejectedValueOnce(new Error());
    await expect(check(data)).rejects.toThrow();
  } finally {
    vi.unstubAllGlobals();
  }
});
