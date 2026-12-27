/* Real renderer / internal Agent acceptance on the separately owned QA profile. */
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const { chromium } = require('playwright');
const repo = path.resolve(__dirname, '../..');
const output = path.join(repo, 'artifacts/engineering-workspace');
const qa = JSON.parse(fs.readFileSync(path.join(repo,
  'artifacts/native-modeling-efficiency/engineering-foundation/qa-window.json'), 'utf8'));
const stage = process.argv[2];
assert.match(stage, /^[a-z0-9-]+$/);
const run = process.argv.includes('--send');
const reportPath = path.join(output, `agent-${stage}.json`);
const write = value => fs.writeFileSync(reportPath, JSON.stringify(value, null, 2));
let browser, report;
(async () => {
  browser = await chromium.connectOverCDP(qa.cdp);
  const page = browser.contexts()[0].pages().find(p => p.url().includes(qa.marker));
  assert.ok(page, 'Only the owned QA page may be used.');
  assert.ok(page.url().includes(`resumeSessionId=${qa.sessionId}`));
  const snapshot = () => page.evaluate(async (qa) => {
    const sessions = await import('/src/acp/sessions.ts');
    const { acpChatSessionStore } = await import('/src/acp/chatSessionStore.ts');
    const exported = JSON.parse(await sessions.acpExportSession(qa.sessionId));
    const parts = exported.conversation.flatMap(m => m.content || []);
    const chat = acpChatSessionStore.getSnapshot(qa.sessionId);
    return { chatState: chat?.chatState, activePrompt: Boolean(chat?.activePromptAttemptId),
      calls: parts.filter(p => p.type === 'toolRequest').map(p => ({...(p.toolCall?.value||p.toolCall), requestId:p.id})),
      responses: parts.filter(p => p.type === 'toolResponse').map(p => ({...(p.toolResult?.value||p.toolResult), requestId:p.id})),
      native: await window.electron.geometry.state(qa.directory),
      assistantText: exported.conversation.filter(m => m.role === 'assistant').slice(-1)
        .flatMap(m => m.content || []).filter(p => p.type === 'text').map(p => p.text).join('\n'),
      alerts: [...document.querySelectorAll('[role=alert]')].map(e => e.textContent),
      phase: [...document.querySelectorAll('button')].filter(e => ['前处理','后处理'].includes(e.textContent.trim()))
        .map(e => ({label:e.textContent,pressed:e.getAttribute('aria-pressed'),selected:e.getAttribute('data-state')})),
    };
  }, qa);
  const before = await snapshot();
  if (!run) {
    console.log(JSON.stringify({chatState:before.chatState,calls:before.calls.length,
      latest:before.calls.slice(-4).map(c=>c.name),task:before.native.task?.status,
      engineering:before.native.engineering,workspace:before.native.workspace,
      assistantText:before.assistantText}));
    return;
  }
  assert.equal(before.chatState, 'idle');
  assert.ok(!fs.existsSync(reportPath), 'Keep previous acceptance evidence.');
  const prompt = fs.readFileSync(path.join(output, `prompt-${stage}.txt`), 'utf8');
  report = {passed:false,qa,stage,prompt,startedAt:new Date().toISOString(),baselineCalls:before.calls.length,
    observations:[],rendererErrors:[],navigation:[],protocolEvents:[]};
  page.on('pageerror', error=>report.rendererErrors.push(error.message));
  page.on('framenavigated',frame=>{if(frame===page.mainFrame())report.navigation.push({at:new Date().toISOString(),url:frame.url()});});
  const connection=await page.context().newCDPSession(page);
  await connection.send('Network.enable');
  connection.on('Network.webSocketFrameReceived',event=>{
    try{const frame=JSON.parse(event.response.payloadData);
      if(frame.type==='full-reload'||frame.result?.stopReason||frame.error)
        report.protocolEvents.push({at:new Date().toISOString(),type:frame.type,stopReason:frame.result?.stopReason,error:frame.error});
    }catch{}
  });
  await page.evaluate(directory=>window.electron.workflow.setMode(directory,'automatic'),qa.directory);
  await page.locator('[data-testid="chat-input"]:visible').last().fill(prompt);
  await page.getByRole('button',{name:/^(发送|Send)$/}).last().click();
  write(report);
  const started=Date.now();let key='',idle=0;
  while(Date.now()-started<900000){
    const state=await snapshot();
    const next=JSON.stringify([state.calls.length,state.chatState,state.native.task?.status,
      state.native.document?.revision,state.native.engineering?.revision,state.native.workspace]);
    if(next!==key){
      key=next;
      const observation={at:new Date().toISOString(),seconds:(Date.now()-started)/1000,
        calls:state.calls.length,latest:state.calls.at(-1)?.name,chat:state.chatState,
        nativeStatus:state.native.task?.status,engineeringRevision:state.native.engineering?.revision,
        workspace:state.native.workspace};
      report.observations.push(observation);console.log(JSON.stringify(observation));write(report);
    }
    if(state.calls.length>before.calls.length && state.chatState==='idle'&&!state.activePrompt){
      idle ||= Date.now();
      if(Date.now()-idle>2500){
        report.final=state;report.completedAt=new Date().toISOString();report.seconds=(Date.now()-started)/1000;
        report.passed=Boolean(state.assistantText.trim())&&!report.rendererErrors.length;
        write(report);assert.ok(report.passed,'Actual internal Agent did not finish cleanly.');
        console.log(JSON.stringify({passed:true,path:reportPath,seconds:report.seconds,calls:state.calls.length-before.calls.length}));
        return;
      }
    }else idle=0;
    await new Promise(r=>setTimeout(r,1500));
  }
  throw new Error('Internal Agent acceptance timed out; retained actual evidence.');
})().catch(error=>{if(report){report.error=error.stack||String(error);write(report);}console.error(error.stack||String(error));process.exitCode=1;})
  .finally(async()=>{if(browser)await browser.close();});
