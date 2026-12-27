/* User-authorized real example conversation in the product, not a canned case. */
const fs=require('node:fs');
const path=require('node:path');
const assert=require('node:assert/strict');
const {chromium}=require('playwright');
const repo=path.resolve(__dirname,'../..'),out=process.env.PARTICRAFT_QA_ARTIFACTS
 ? path.resolve(repo,process.env.PARTICRAFT_QA_ARTIFACTS):path.join(repo,'artifacts/example-grasp');
const workspace=JSON.parse(fs.readFileSync(path.join(out,'workspace.json'),'utf8'));
const stage=process.argv[2];assert.match(stage,/^[a-z0-9-]+$/);
const file=path.join(out,`dialogue-${stage}.json`);
assert(!fs.existsSync(file),'Preserve existing real conversation evidence');
let browser,report;
(async()=>{
 browser=await chromium.connectOverCDP(workspace.cdp);
 const page=browser.contexts()[0].pages().find(p=>p.url().includes(workspace.marker));
 assert(page&&page.url().includes(`resumeSessionId=${workspace.sessionId}`));
 const snapshot=(detailed=false)=>page.evaluate(async ({w,detailed})=>{
  const {acpExportSession}=await import('/src/acp/sessions.ts');
  const {acpChatSessionStore}=await import('/src/acp/chatSessionStore.ts');
  const s=acpChatSessionStore.getSnapshot(w.sessionId);
  // Live observation must not repeatedly export and transfer the whole chat.
  // Long engineering sessions contain large schemas and image payloads.
  const messages=detailed?JSON.parse(await acpExportSession(w.sessionId)).conversation:s?.messages||[];
  const parts=messages.flatMap(m=>m.content||[]);
  const native=await window.electron.geometry.state(w.workspace.path);
  return{chatState:s?.chatState,activePrompt:Boolean(s?.activePromptAttemptId),
   calls:parts.filter(p=>p.type==='toolRequest').map(p=>{const c=p.toolCall?.value||p.toolCall;return detailed?{...c,requestId:p.id}:{name:c?.name,requestId:p.id};}),
   responses:parts.filter(p=>p.type==='toolResponse').map(p=>{const r=p.toolResult?.value||p.toolResult;return detailed?{...r,requestId:p.id}:{requestId:p.id,isError:r?.isError};}),
   lastUserImages:messages.filter(m=>m.role==='user').reduce((sum,m)=>sum+(m.content||[]).filter(p=>p.type==='image').length,0),
   assistantText:messages.filter(m=>m.role==='assistant').at(-1)?.content?.filter(p=>p.type==='text').map(p=>p.text).join('\n')||'',
   native:detailed?native:{task:{status:native.task?.status},document:{revision:native.document?.revision},workspace:{mode:native.workspace?.mode}}};
 },{w:workspace,detailed});
 // Await the imported store in Node: an async browser predicate can be treated
 // as a truthy Promise before session restoration has actually finished.
 const loadingStarted=Date.now();let before;
 while(Date.now()-loadingStarted<120000){
  const loaded=await page.evaluate(async sessionId=>{
   const {acpChatSessionStore}=await import('/src/acp/chatSessionStore.ts');
   const s=acpChatSessionStore.getSnapshot(sessionId);
   return Boolean(s)&&s.chatState!=='loadingConversation';
  },workspace.sessionId);
  if(loaded){before=await snapshot(true);break;}
  await new Promise(r=>setTimeout(r,200));
 }
 assert(before,'Session restoration timed out before sending; no prompt was sent');
 assert.equal(before.chatState,'idle');
 report={passed:false,stage,workspace,startedAt:new Date().toISOString(),baselineCalls:before.calls.length,observations:[],rendererErrors:[]};
 page.on('pageerror',e=>report.rendererErrors.push(e.message));
 const prompt=fs.readFileSync(path.join(out,`prompt-${stage}.txt`),'utf8');report.prompt=prompt;
 const input=page.locator('[data-testid=chat-input]:visible').last();
 if(process.argv.includes('--drawing')){
  const sources=JSON.parse(fs.readFileSync(path.join(out,'sources.json'),'utf8'));
  await page.locator('input[type=file]').last().setInputFiles(sources[0].path);
  await page.waitForFunction(()=>[...document.querySelectorAll('img')].some(i=>i.src.startsWith('data:image/')));
 }
 if(process.argv.includes('--decision')){
  const decision=page.getByTestId('workflow-decision');
  await decision.locator('textarea').fill(prompt);
  await decision.locator('button').last().click();
 }else{
  await input.fill(prompt);
  await page.getByRole('button',{name:/^(发送|Send)$/}).last().click();
 }
 const write=()=>fs.writeFileSync(file,JSON.stringify(report,null,2));write();
 const start=Date.now();let key='',idle=0;
 while(Date.now()-start<1800000){
  let s=await snapshot();
  const next=JSON.stringify([s.calls.length,s.chatState,s.native.task?.status,s.native.document?.revision,s.native.workspace?.mode]);
  if(next!==key){key=next;const v={at:new Date().toISOString(),seconds:(Date.now()-start)/1000,calls:s.calls.length,latest:s.calls.at(-1)?.name,chat:s.chatState,nativeStatus:s.native.task?.status,revision:s.native.document?.revision,mode:s.native.workspace?.mode};report.observations.push(v);write();console.log(JSON.stringify(v));}
  if(s.chatState==='idle'&&!s.activePrompt){idle ||= Date.now();if(Date.now()-idle>4000){s=await snapshot(true);report.final=s;report.seconds=(Date.now()-start)/1000;report.completedAt=new Date().toISOString();const answered=new Set(s.responses.map(r=>r.requestId));report.unanswered=s.calls.slice(before.calls.length).filter(c=>!answered.has(c.requestId)).map(c=>({name:c.name,requestId:c.requestId}));report.passed=Boolean(s.assistantText.trim())&&!report.rendererErrors.length&&!report.unanswered.length;write();assert(report.passed,'The internal Agent turn ended with an error or unanswered tool calls; do not resend submitted jobs');console.log(JSON.stringify({passed:true,file,seconds:report.seconds,calls:s.calls.length-before.calls.length,userImages:s.lastUserImages}));return;}}else idle=0;
  await new Promise(r=>setTimeout(r,1500));
 }
 throw Error('Conversation observation timed out; inspect ongoing state rather than resending the task');
})().catch(e=>{if(report){report.error=e.stack||String(e);fs.writeFileSync(file,JSON.stringify(report,null,2));}console.error(e.stack||String(e));process.exitCode=1;})
.finally(async()=>{if(browser)await browser.close();});
