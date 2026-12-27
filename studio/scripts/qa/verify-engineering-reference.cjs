/* Actual native engineering menu -> host polling -> current chat draft. */
const fs=require('node:fs');
const path=require('node:path');
const assert=require('node:assert/strict');
const {execFile}=require('node:child_process');
const {promisify}=require('node:util');
const {chromium}=require('playwright');
const repo=path.resolve(__dirname,'../..');
const qa=JSON.parse(fs.readFileSync(path.join(repo,'artifacts/native-modeling-efficiency/engineering-foundation/qa-window.json'),'utf8'));
const file=path.join(repo,'artifacts/engineering-workspace/engineering-reference-live.json');
assert(!fs.existsSync(file),'Preserve prior live acceptance evidence');
const report={passed:false,startedAt:new Date().toISOString(),rendererErrors:[]};
let browser;
(async()=>{
 browser=await chromium.connectOverCDP(qa.cdp);
 const page=browser.contexts()[0].pages().find(p=>p.url().includes(qa.marker));
 assert(page&&page.url().includes(`resumeSessionId=${qa.sessionId}`));
 page.on('pageerror',error=>report.rendererErrors.push(error.message));
 const identity=await page.evaluate(async qa=>{
  const {acpChatSessionStore}=await import('/src/acp/chatSessionStore.ts');
  const chat=acpChatSessionStore.getSnapshot(qa.sessionId);
  return{chat:chat?.chatState,active:Boolean(chat?.activePromptAttemptId),state:await window.electron.geometry.state(qa.directory)};
 },qa);
 assert.equal(identity.chat,'idle');assert.equal(identity.active,false);
 assert.equal(identity.state.engine.active_directory,qa.directory);
 report.engine=identity.state.engine;
 const input=page.locator('[data-testid=chat-input]:visible').last();
 report.before=await input.inputValue();
 const {stdout}=await promisify(execFile)(path.join(repo,'.local/runtime/python/python.exe'),
  ['-X','utf8','-I',path.join(__dirname,'verify-engineering-native-ui.py'),'--ai-idle-confirmed','--no-window-capture'],
  {cwd:repo,encoding:'utf8',windowsHide:true,timeout:90000,maxBuffer:1024*1024});
 const native=JSON.parse(stdout.trim());
 report.nativeUI=native;
 assert(native.ok&&native.native_pid===identity.state.engine.pid);
 await page.waitForFunction(before=>{
  const input=[...document.querySelectorAll('[data-testid=chat-input]')].find(e=>e.getBoundingClientRect().width>0);
  return input&&input.value!==before&&input.value.includes('引用工程中的 云图与结果：');
 },report.before,{timeout:20000});
 report.after=await input.inputValue();
 report.persistentReference=JSON.parse(fs.readFileSync(native.path,'utf8')).engineering_reference;
 const actual=await page.evaluate(directory=>window.electron.geometry.state(directory),qa.directory);
 assert.equal(actual.engine.pid,identity.state.engine.pid);
 assert.equal(actual.engine.runtime_id,identity.state.engine.runtime_id);
 assert.equal(actual.workspace.mode,'post');
 assert(report.after.startsWith(report.before));
 assert(!report.after.includes('job-')&&!report.after.includes('node_id'));
 assert.equal(report.rendererErrors.length,0);
 report.passed=true;
})().catch(error=>{report.error=error.stack||String(error);process.exitCode=1;})
.finally(async()=>{
 report.completedAt=new Date().toISOString();fs.writeFileSync(file,JSON.stringify(report,null,2));
 if(browser)await browser.close();
 console.log(JSON.stringify({passed:report.passed,file,error:report.error}));
});
