import { execFileSync } from 'node:child_process';
import { resolve } from 'node:path';
import { expect, it } from 'vitest';
import { createAcpSessionNotificationAdapter } from '../sessionNotificationAdapter';

const host = (script: string, input = '') =>
  execFileSync('python', ['-B', '-c', script], {
    encoding: 'utf8',
    input,
    maxBuffer: 16000000,
    env: {
      ...process.env,
      PYTHONUTF8: '1',
      PYTHONPATH: resolve('../../services/particraft-agent/src'),
    },
  });

it('replays the production receipt after restart without feeding evidence back into history', () => {
  const setup = `
import json,sys,asyncio
from types import SimpleNamespace
from particraft_agent.state_ledger import receipt,HistoryReader,dump
from particraft_agent.context_compiler import compile_context
s=SimpleNamespace(cwd="synthetic",id="one",messages=[])
`;
  const saved = host(
    setup +
      `
s.messages=[dict(role="user",content="inspect"),dict(role="tool",tool_call_id="t",content=dump(dict(structuredContent=dict(revision=7,stdout="MARK"*100000,password="private"))),_images=[dict(data="A"*100000,mimeType="image/png")])]
print(dump([s.messages,receipt(s,1)]))
`
  );
  const rawOutput = JSON.parse(
    host(
      setup +
        `
s.messages,r=json.load(sys.stdin)
assert receipt(s,1)==r
h=r["refs"][0]["handle"]
def read(**kw): return asyncio.run(HistoryReader(s).call(dict(handle=h,**kw)))
text=read()["structuredContent"]["original"]
assert "private" not in text and read(start=15,end=100)["structuredContent"]["original"]==text[15:100]
s.id="two"
assert read()["isError"]
s.id="one"
s.messages.extend([dict(role="tool",tool_call_id="u",content=dump(read())),dict(role="user",content="next")])
ctx=dump(compile_context(s))
assert "MARK" not in ctx and "AAAA" not in ctx and len(ctx)<5000
print(dump(r))
`,
      saved
    )
  );
  const adapter = createAcpSessionNotificationAdapter();
  adapter.apply({
    sessionId: 'one',
    update: {
      sessionUpdate: 'tool_call_update',
      toolCallId: 't',
      status: 'completed',
      rawOutput,
      content: [
        {
          type: 'content',
          content: { type: 'image', mimeType: 'image/png', data: 'A'.repeat(100000) },
        },
      ],
    },
  });
  const history = JSON.stringify(adapter.getMessages());
  expect(history).toContain('artifact://history/');
  expect(history).toContain('"revision":7');
  expect(history).not.toMatch(/MARK|AAAA|private|model_view/);
  expect(history.length).toBeLessThan(4000);
});

it('keeps legacy failures readable and removes credentials', () => {
  const adapter = createAcpSessionNotificationAdapter();
  adapter.apply({
    sessionId: 'one',
    update: {
      sessionUpdate: 'tool_call_update',
      toolCallId: 'x',
      status: 'failed',
      rawOutput: 'permission denied Bearer private',
    },
  });
  const history = JSON.stringify(adapter.getMessages());
  expect(history).toContain('permission denied');
  expect(history).not.toContain('private');
});

it('preserves inline deliverable engineering charts while folding diagnostic screenshots', () => {
  const validHash = 'a'.repeat(64);
  const validRev = 'b'.repeat(64);
  const ref = {
    handle: `artifact://history/1/image-0/${validHash}/${validRev}`,
    kind: 'image',
    workspace_scope: validHash,
    revision: validRev,
    byte_length: 128,
  };
  const imageBlock = {
    type: 'content' as const,
    content: { type: 'image' as const, mimeType: 'image/png', data: 'iVBORw0KGgoAAAANSUhEUg==' },
  };

  const deliverableAdapter = createAcpSessionNotificationAdapter();
  deliverableAdapter.apply({
    sessionId: 'one',
    update: {
      sessionUpdate: 'tool_call_update',
      toolCallId: 'plot-1',
      status: 'completed',
      rawOutput: {
        schema_version: 1,
        artifact_class: 'deliverable',
        ui_view: { title: 'Force-Displacement Curve', artifact_class: 'deliverable' },
        refs: [ref],
      },
      content: [imageBlock],
    },
  });
  const deliverableMsg = JSON.stringify(deliverableAdapter.getMessages());
  expect(deliverableMsg).toContain('iVBORw0KGgoAAAANSUhEUg==');
  expect(deliverableMsg).toContain(ref.handle);
  expect(deliverableMsg).toContain('"artifact_class":"deliverable"');

  const diagnosticAdapter = createAcpSessionNotificationAdapter();
  diagnosticAdapter.apply({
    sessionId: 'one',
    update: {
      sessionUpdate: 'tool_call_update',
      toolCallId: 'diag-1',
      status: 'completed',
      rawOutput: {
        schema_version: 1,
        artifact_class: 'diagnostic',
        ui_view: { title: 'Viewport Check', artifact_class: 'diagnostic' },
        refs: [ref],
      },
      content: [imageBlock],
    },
  });
  const diagnosticMsg = JSON.stringify(diagnosticAdapter.getMessages());
  expect(diagnosticMsg).not.toContain('iVBORw0KGgoAAAANSUhEUg==');
  expect(diagnosticMsg).toContain(ref.handle);
});
