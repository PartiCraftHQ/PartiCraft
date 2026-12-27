/* Actual header clicks, using only the currently owned QA conversation. */
const assert=require('node:assert/strict');
const fs=require('node:fs');
const path=require('node:path');
const {chromium}=require('playwright');
const repo=path.resolve(__dirname,'../..');
const qa=JSON.parse(fs.readFileSync(path.join(repo,'artifacts/native-modeling-efficiency/engineering-foundation/qa-window.json'),'utf8'));
(async()=>{
 const browser=await chromium.connectOverCDP(qa.cdp);
 try{
  const page=browser.contexts()[0].pages().find(p=>p.url().includes(qa.marker));assert.ok(page);
  const state=()=>page.evaluate(directory=>window.electron.geometry.state(directory),qa.directory);
  if((await state()).workspace?.mode==='pre'){
   await page.getByRole('tab',{name:'后处理',exact:true}).click();
   await page.getByRole('tab',{name:'后处理',exact:true,selected:true}).waitFor();
  }
  const before=await state();assert.equal(before.workspace?.mode,'post');
  await page.locator('[data-native-geometry-slot]').evaluate(e=>e.setAttribute('data-engineering-qa-mounted','original'));
  const steps=[];
  for(const [name,mode] of [['前处理','pre'],['后处理','post'],['前处理','pre'],['后处理','post']]){
   await page.getByRole('tab',{name,exact:true}).click();
   await page.waitForFunction(({directory,mode})=>window.electron.geometry.state(directory).then(s=>s.workspace?.mode===mode&&!s.workspace.pending),{directory:qa.directory,mode},{timeout:20000});
   await page.getByRole('tab',{name,exact:true,selected:true}).waitFor();
   assert.equal(await page.getByRole('tab',{name,exact:true}).getAttribute('aria-selected'),'true');
   const actual=await state();
   assert.equal(actual.engine.pid,before.engine.pid);assert.equal(actual.engine.runtime_id,before.engine.runtime_id);
   assert.equal(await page.locator('[data-native-geometry-slot]').getAttribute('data-engineering-qa-mounted'),'original');
   steps.push({name,workspace:actual.workspace});
  }
  const after=await state();
  for(const key of ['job_id','field','component','sample_index'])assert.equal(after.workspace[key],before.workspace[key]);
  fs.writeFileSync(path.join(repo,'artifacts/engineering-workspace/header-clicks.json'),JSON.stringify({passed:true,at:new Date().toISOString(),same_native_process:true,same_dom_slot:true,selection_preserved:true,before:before.workspace,after:after.workspace,steps},null,2));
  console.log(JSON.stringify({passed:true,steps:steps.length,pid:after.engine.pid,mode:after.workspace.mode}));
 }finally{await browser.close();}
})().catch(error=>{console.error(error.stack||String(error));process.exitCode=1});
