const {chromium}=require('@playwright/test');
const fs=require('node:fs'),path=require('node:path'),assert=require('node:assert/strict');
const root=path.resolve(__dirname,'../..'), out=path.join(root,'artifacts/desktop');
(async()=>{
 const browser=await chromium.connectOverCDP('http://127.0.0.1:9222');
 const context=browser.contexts()[0];
 const page=context.pages()[0] || await context.waitForEvent('page',{timeout:60000});
 page.setDefaultTimeout(30000);
 await page.waitForURL(/^file:/,{timeout:60000});
 const project=path.join(process.env.TIANIX_QA_DATA || path.join(root,'.local/packaged-check'),'projects/打包版真实计算');
 try {
  assert.ok(page.url().startsWith('file:'));
  await page.getByRole('button',{name:'新建项目',exact:true}).click();
  await page.getByLabel('项目名称',{exact:true}).fill('打包版真实计算');
  await page.getByLabel('工作路径',{exact:true}).fill(project);
  await page.getByRole('dialog').getByRole('button',{name:'新建项目',exact:true}).click();
  await page.getByRole('dialog').waitFor({state:'hidden'});
  const hub=page.getByTestId('project-new-chat');
  await hub.getByLabel('自动化模式').selectOption('automatic');
  await hub.getByTestId('chat-input').fill('做一个新的纯水体溃坝模拟。水箱 0.3×0.1×0.2 米，左端水柱 0.1×0.06×0.12 米。顶部开放，底部和侧面不透水。重力向下，计算 0.02 秒，至少一万个真实水体粒子，输出至少十帧。使用全自动模式合理补齐参数，真正计算并显示结果，交付所有参数与假设。');
  await hub.getByRole('button',{name:'发送',exact:true}).click();
  await page.getByTestId('result-footer').waitFor({timeout:240000});
  await page.getByRole('button',{name:'停止',exact:true}).waitFor({state:'hidden',timeout:120000});
  const directory=fs.readdirSync(path.join(project,'conversations')).map(x=>path.join(project,'conversations',x)).find(x=>fs.existsSync(path.join(x,'.mpm-studio/session-state.json')));
  assert.ok(directory);
  const state=JSON.parse(fs.readFileSync(path.join(directory,'.mpm-studio/session-state.json'),'utf8'));
  assert.ok(state.job_id);
  assert.ok(fs.existsSync(path.join(directory,'reports/模型参数表.md')));
  const canvas=await page.getByLabel('三维模型预览',{exact:true}).boundingBox();
  assert.ok(canvas.width>350 && canvas.height>350);
  await page.screenshot({path:path.join(out,'06-packaged-result.png')});
  fs.writeFileSync(path.join(out,'packaged-report.json'),JSON.stringify({passed:true,url:page.url(),directory,state,canvas},null,2));
  console.log(JSON.stringify({passed:true,directory,job:state.job_id}));
 } catch(e) { await page.screenshot({path:path.join(out,'packaged-failure.png')});console.error(e);process.exitCode=1; }
 finally{await browser.close();}
})().catch(e=>{console.error(e);process.exitCode=1});
