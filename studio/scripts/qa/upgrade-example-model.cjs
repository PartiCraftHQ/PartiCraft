const fs=require('node:fs');
const {chromium}=require('playwright');
(async()=>{
 const w=JSON.parse(fs.readFileSync('artifacts/example-grasp/workspace.json','utf8'));
 const b=await chromium.connectOverCDP(w.cdp);
 try{
  const p=b.contexts()[0].pages().find(p=>p.url().includes(w.marker));
  const buttons=await p.getByRole('button').all();
  let stopped=false;
  for(const el of buttons){if(await el.isVisible()&&/^(停止|Stop)$/.test(await el.getAttribute('aria-label')||'')){await el.click();stopped=true;break;}}
  await p.waitForFunction(async id=>{const {acpChatSessionStore}=await import('/src/acp/chatSessionStore.ts');const s=acpChatSessionStore.getSnapshot(id);return s?.chatState==='idle'&&!s.activePromptAttemptId;},w.sessionId,{timeout:60000});
  const changed=await p.evaluate(async id=>{
   const {acpSetSessionProviderModel}=await import('/src/acp/providers.ts');
   return acpSetSessionProviderModel(id,'openai','deepseek-v4-pro','high');
  },w.sessionId);
  const report={at:new Date().toISOString(),stopped,changed,reason:'Current example requires complex coupled engineering reasoning; align session with configured Pro model and enable thinking. Global provider configuration unchanged.'};
  fs.writeFileSync('artifacts/example-grasp/model-upgrade.json',JSON.stringify(report,null,2));console.log(report);
 }finally{await b.close();}
})().catch(e=>{console.error(e);process.exitCode=1;});
