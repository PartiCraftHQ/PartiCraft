const fs = require('node:fs');
const { chromium } = require('playwright');
(async () => {
  const base = 'artifacts/example-grasp';
  const w = JSON.parse(fs.readFileSync(`${base}/workspace.json`, 'utf8'));
  const browser = await chromium.connectOverCDP(w.cdp);
  try {
    const page = browser.contexts()[0].pages().find(p => p.url().includes(w.marker));
    if (!page) throw Error('Example conversation is not open');
    const value = await page.evaluate(async w => {
      const { acpExportSession } = await import('/src/acp/sessions.ts');
      return JSON.parse(await acpExportSession(w.sessionId));
    }, w);
    fs.writeFileSync(`${base}/session-current.json`, JSON.stringify(value, null, 2));
    const parts = value.conversation.flatMap(m => m.content || []);
    const calls = parts.filter(p => p.type === 'toolRequest');
    const replies = parts.filter(p => p.type === 'toolResponse');
    console.log(JSON.stringify({ calls: calls.length,
      latestCalls: calls.slice(-5).map(p => { const c=p.toolCall?.value||p.toolCall; return {name:c?.name,title:c?.arguments?.title,job_id:c?.arguments?.job_id}; }),
      latestReplies: replies.slice(-4).map(p => { const r=p.toolResult?.value||p.toolResult; const s=r?.structuredContent; return {isError:r?.isError,ok:s?.ok,summary:s?.summary,error:s?.error,job:s?.job,events:s?.events,content:s?undefined:r?.content}; }),
      text: value.conversation.filter(m => m.role === 'assistant').at(-1)?.content?.filter(p => p.type === 'text').map(p => p.text).join('\n')
    }, null, 2).slice(0, 13000));
  } finally { await browser.close(); }
})().catch(e => { console.error(e); process.exitCode = 1; });
