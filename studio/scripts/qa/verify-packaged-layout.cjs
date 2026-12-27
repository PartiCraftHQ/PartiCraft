const { chromium } = require('@playwright/test');
const fs = require('node:fs'), path = require('node:path'), assert = require('node:assert/strict');
const root = path.resolve(__dirname,'../..');
(async()=>{
 const browser=await chromium.connectOverCDP('http://127.0.0.1:9222');
 try{
  const page=browser.contexts()[0].pages()[0];
  const measurements=[];
  for(const [width,height] of [[1366,768],[940,800],[1400,900]]){
   await page.setViewportSize({width,height});
   await page.waitForFunction(w=>innerWidth===w,width);
   await page.getByTestId('result-footer').waitFor();
   const viewport=page.getByLabel('三维模型预览',{exact:true});
   const canvas=await viewport.boundingBox();
   const send=await page.getByRole('button',{name:'发送',exact:true}).boundingBox();
   assert.ok(canvas.width>=350,JSON.stringify(canvas));
   assert.ok(send.x+send.width<=canvas.x,'Send button overlaps viewer');
   const size=await page.evaluate(()=>({width:innerWidth,height:innerHeight}));
   assert.ok(canvas.x+canvas.width<=size.width+1,'Viewer clipped by window');
   await page.screenshot({path:path.join(root,`artifacts/desktop/packaged-${width}.png`)});
   measurements.push({size,canvas,send});
  }
  // Changing routes must restore this session's result without another AI turn.
  const url=page.url();
  await page.getByRole('button',{name:'新对话',exact:true}).click();
  await page.getByTestId('project-new-chat').waitFor();
  await page.goto(url);
  await page.getByTestId('result-footer').waitFor({timeout:30000});
  await page.screenshot({path:path.join(root,'artifacts/desktop/07-packaged-restored.png')});
  fs.writeFileSync(path.join(root,'artifacts/desktop/packaged-layout.json'),JSON.stringify({passed:true,measurements,restoredUrl:url},null,2));
  console.log(JSON.stringify({passed:true,sizes:measurements.map(x=>x.size),restored:true}));
 }finally{
  const page=browser.contexts()[0].pages()[0];
  if(page){const cdp=await page.context().newCDPSession(page);await cdp.send('Emulation.clearDeviceMetricsOverride');}
  await browser.close();
 }
})().catch(e=>{console.error(e);process.exitCode=1});
