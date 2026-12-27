/* Real-instance regression driver. Connects only; never launches or recovers CAD. */
const fs = require('node:fs');
const path = require('node:path');
const { execFile } = require('node:child_process');
const { readNative, identityMatches, assertListener } = require('../dev/diagnose.cjs');
const REPO = path.resolve(__dirname, '../..');
const WORK = path.resolve(REPO, '../control/work/V2-04');
const delay = (ms) => new Promise((resolve) => setTimeout(resolve, ms));
const read = (file) => JSON.parse(fs.readFileSync(file, 'utf8').replace(/^\uFEFF/, ''));
const samePath = (a, b) => typeof a === 'string' && typeof b === 'string' && path.resolve(a).toLowerCase() === path.resolve(b).toLowerCase();
const within = (root, target) => { const p = path.relative(root, target); return Boolean(p) && !p.startsWith('..') && !path.isAbsolute(p); };
const CHECKS = ['handles', 'parent_chain', 'window_styles', 'owner', 'visibility', 'bounds', 'dpi_context', 'z_order'];
const MANUAL = [125, 150, 200].map((percent) => ({ status: 'manual', id: `system-dpi-${percent}`, instructions: `在隔离桌面把 Windows 显示缩放设为 ${percent}%，重新登录（如系统要求）并重启审阅实例，重新运行完整矩阵；检查每一步 bounds 最大误差 ≤ 1 物理像素、DPI 上下文一致、原生右键菜单贴近触发点。不得由本脚本修改系统显示设置。` }));

class Blocked extends Error { constructor(message) { super(message); this.name = 'Blocked'; } }

function validateReceipt(receipt, main, options) {
  if (!receipt || !Number.isInteger(receipt.electron) || receipt.electron <= 0 || !samePath(receipt.data, path.join(REPO, '.local/data')))
    throw new Blocked('Review ownership receipt is missing or does not identify this V2 data directory');
  if (main.pid !== receipt.electron || !samePath(main.cwd, path.join(REPO, 'apps/studio')) || !samePath(main.executable, path.join(REPO, 'node_modules/electron/dist/electron.exe')))
    throw new Blocked('Inspector is not the Electron incarnation selected by the review ownership receipt');
  if (Number(main.cdpPort) !== options.cdpPort) throw new Blocked('Inspector/CDP ports disagree');
}

function assess(host, ack, fresh, expectedVisible) {
  const errors = [], inv = ack?.invariants;
  if (!host?.request_id || host.request_id !== ack?.request_id || host.request_id !== inv?.request_id) errors.push('request/ack/invariant identity mismatch');
  if (inv?.schema !== 'particraft-native-embedding/v1') errors.push('host invariant checker unavailable');
  for (const key of CHECKS) if (inv?.checks?.[key]?.ok !== true) errors.push(`host invariant ${key} is not verified`);
  if (inv?.ok !== true || inv?.violations?.length) errors.push('host invariants contain violations or unknown results');
  if (!fresh?.ok) errors.push('fresh user32 probe failed');
  if (typeof expectedVisible === 'boolean' && (fresh?.expected_visible !== expectedVisible || inv?.expected_visible !== expectedVisible)) errors.push(`expected native visibility ${expectedVisible}`);
  return { ok: !errors.length, errors };
}

function summarize(report) {
  const counts = Object.fromEntries(['passed', 'failed', 'blocked', 'manual', 'skipped'].map((status) => [status, report.steps.filter((step) => step.status === status).length]));
  return { schema: report.schema, passed: !counts.failed && !counts.blocked && counts.passed > 0,
    automated_complete: !counts.failed && !counts.blocked && counts.passed > 0, counts,
    manual_complete: false, output: report.output, error: report.error };
}

function assertContinuity(before, after) {
  if(before.pid!==after.pid || before.runtime_id!==after.runtime_id || !identityMatches(before.process_identity,after.process_identity))
    throw Error('Native runtime restarted/reconnected during a window or overlay step');
}

function args(argv) {
  const options = { mainPort: 9327, cdpPort: 9427, rendererPort: 5277,
    sessionReceipt: path.resolve(REPO, '../control/work/review/electron-owned.json') };
  const keys = new Map([['--out', 'out'], ['--config', 'config'], ['--session-id', 'sessionId'], ['--session-receipt', 'sessionReceipt'], ['--main-port', 'mainPort'], ['--cdp-port', 'cdpPort'], ['--renderer-port', 'rendererPort']]);
  for (let i = 0; i < argv.length; i++) {
    const key = keys.get(argv[i]);
    if (!key || !argv[i+1] || argv[i+1].startsWith('--')) throw Error(`Unknown/incomplete option: ${argv[i]}`);
    options[key] = argv[++i];
  }
  for (const key of ['mainPort', 'cdpPort', 'rendererPort']) {
    options[key] = Number(options[key]);
    if (!Number.isInteger(options[key]) || options[key] < 1 || options[key] > 65535) throw Error(`Invalid ${key}`);
  }
  if (!options.out) throw Error('--out is required');
  options.out = path.resolve(options.out);
  if (!within(WORK, options.out) || fs.existsSync(options.out)) throw Error('--out must be a new directory under control/work/V2-04');
  return options;
}

async function python(script, request, flags = []) {
  return new Promise((resolve, reject) => {
    const child = execFile(path.join(REPO, '.local/tools/python-builder/python.exe'), ['-X', 'utf8', '-I', script, ...flags],
      { windowsHide: true, timeout: 15000, maxBuffer: 2*1024*1024 }, (error, stdout, stderr) => {
        let result;
        try { result = JSON.parse(stdout); } catch { return reject(new Blocked(`Native probe did not return JSON: ${stderr || error?.message || ''}`)); }
        if (!result.ok) reject(new Blocked(result.error || 'Native probe unavailable')); else resolve(result.result);
      });
    child.stdin.end(JSON.stringify(request));
  });
}

async function inspector(port) {
  let response;
  try { response = await fetch(`http://127.0.0.1:${port}/json/list`, { signal: AbortSignal.timeout(5000) }); }
  catch(error) { throw new Blocked(`Main inspector on loopback port ${port} is unavailable: ${error.message}`); }
  const targets = await response.json();
  if (targets.length !== 1 || !targets[0].webSocketDebuggerUrl) throw new Blocked('Expected exactly one main inspector target');
  const endpoint = new URL(targets[0].webSocketDebuggerUrl);
  if (!['127.0.0.1', 'localhost'].includes(endpoint.hostname)) throw new Blocked('Inspector endpoint is not loopback');
  const socket = new WebSocket(endpoint), pending = new Map();
  let next = 0;
  await new Promise((resolve, reject) => { socket.addEventListener('open', resolve, { once: true }); socket.addEventListener('error', reject, { once: true }); });
  socket.addEventListener('message', ({ data }) => {
    const message = JSON.parse(data), request = pending.get(message.id);
    if (!request) return;
    pending.delete(message.id); clearTimeout(request.timer);
    if (message.error) request.reject(Error(message.error.message)); else request.resolve(message.result);
  });
  return { async evaluate(code) {
    const expression = `(async()=>{const require=process.getBuiltinModule('module').createRequire(process.cwd()+'/package.json');return await eval(${JSON.stringify(code)});})()`;
    const result = await new Promise((resolve, reject) => {
      const id = ++next, timer = setTimeout(() => { pending.delete(id); reject(Error('Inspector outcome unknown after 15 seconds; operation was not replayed')); }, 15000);
      pending.set(id, { resolve, reject, timer });
      socket.send(JSON.stringify({ id, method: 'Runtime.evaluate', params: { expression, returnByValue: true, awaitPromise: true } }));
    });
    if (result.exceptionDetails) throw Error(result.exceptionDetails.exception?.description || result.exceptionDetails.text);
    return result.result?.value;
  }, close() { for (const p of pending.values()) { clearTimeout(p.timer); p.reject(Error('Inspector disconnected')); } pending.clear(); socket.close(); } };
}

const MAIN = `(()=>{const {app,BrowserWindow,screen}=require('electron');return {pid:process.pid,cwd:process.cwd(),executable:process.execPath,cdpPort:app.commandLine.getSwitchValue('remote-debugging-port'),displays:screen.getAllDisplays().map(d=>({id:d.id,bounds:d.bounds,workArea:d.workArea,scaleFactor:d.scaleFactor})),windows:BrowserWindow.getAllWindows().map(w=>({id:w.id,url:w.webContents.getURL(),bounds:w.getBounds(),normalBounds:w.getNormalBounds(),maximized:w.isMaximized(),minimized:w.isMinimized(),visible:w.isVisible()}))};})()`;

async function renderer(page) {
  return page.evaluate(async () => {
    const url = new URL(location.href), query = new URLSearchParams(url.hash.split('?')[1] || url.search);
    const sessionId = query.get('resumeSessionId');
    const { acpChatSessionStore } = await import('/src/acp/chatSessionStore.ts');
    const state = sessionId && acpChatSessionStore.getSnapshot(sessionId);
    const directory = state?.session?.working_dir;
    const project = directory && await window.electron.projects.resolve(directory);
    const slot = [...document.querySelectorAll('[data-native-geometry-slot]')].find((e) => { const r=e.getBoundingClientRect(); return r.width>2 && r.height>2 && !e.closest('[aria-hidden="true"]'); });
    const rect = slot?.getBoundingClientRect();
    const overlays = [...document.querySelectorAll('[role="dialog"], [role="alertdialog"], [role="menu"], [role="listbox"], [data-native-geometry-overlay]')].flatMap((e) => {
      const r=e.getBoundingClientRect(), s=getComputedStyle(e);
      if (e.closest('[aria-hidden="true"]') || s.display==='none' || s.visibility==='hidden' || !r.width || !r.height) return [];
      return [{ role:e.getAttribute('role'), bounds:{x:r.x,y:r.y,width:r.width,height:r.height}, overlapsSlot:Boolean(rect && r.left<rect.right && r.right>rect.left && r.top<rect.bottom && r.bottom>rect.top) }];
    });
    return { sessionId, directory, project:project && {name:project.project?.name,rootPath:project.project?.rootPath},
      busy:Boolean(state?.activePromptAttemptId || state?.activeRunId || state?.chatState==='streaming'),
      slot:rect && {x:rect.x,y:rect.y,width:rect.width,height:rect.height}, overlays };
  });
}

async function navigationTargets(page, initial, config) {
  const candidates=await page.evaluate(async()=>{
    const {acpListRecentSessions}=await import('/src/acp/sessions.ts');
    const sessions=await acpListRecentSessions(100);
    const result=[];
    for(const session of sessions) {
      if(!session.workingDir)continue;
      let workspace;
      try {workspace=await window.electron.projects.resolve(session.workingDir);}catch {continue;}
      if(workspace?.project?.name==='内部测试（可统一删除）')result.push({sessionId:session.id,name:session.name,directory:session.workingDir,project:workspace.project.rootPath});
    }
    return result;
  });
  const current=candidates.find(s=>s.sessionId===initial.sessionId);
  if(!config.returnSelector && current?.name)config.returnSelector=`text=${JSON.stringify(current.name)}`;
  config.navigation||={};
  for(const kind of ['conversation','project']) {
    if(config.navigation[kind])continue;
    const target=candidates.find(s=>{
      if(s.sessionId===initial.sessionId || !s.name || !(kind==='conversation'?samePath(s.project,initial.project.rootPath):!samePath(s.project,initial.project.rootPath)))return false;
      try{return readNative(s.directory).engine?.status==='ready';}catch{return false;}
    });
    if(target)config.navigation[kind]={selector:`text=${JSON.stringify(target.name)}`,directory:target.directory,sessionId:target.sessionId};
  }
  return {navigation:config.navigation,returnSelector:config.returnSelector};
}

async function run(options) {
  fs.mkdirSync(options.out, { recursive: true });
  const report = { schema:'particraft-native-embedding-matrix/v1', started_at:new Date().toISOString(), output:options.out,
    steps:[], limitations:['Automated evidence is HWND/DOM/receipt evidence, not a screenshot or visual-quality acceptance.', 'No CAD model or solver task is created. Existing QA conversations must already contain a ready native view.', 'Host receipts are transition snapshots. Fresh user32 observations accompany every invariant result; unchanged receipt timestamps are not fabricated freshness.'] };
  const config = options.config ? read(options.config) : {};
  let main, browser, page, windowId, original, initialRenderer, windowMutated=false;
  const nativeIdentities=new Map();
  const save = () => { report.summary=summarize(report); fs.writeFileSync(path.join(options.out,'matrix.json'),JSON.stringify(report,null,2)); };
  const step = async (id, action, expectedVisible) => {
    const item = { id, started_at:new Date().toISOString() };
    report.steps.push(item);
    try {
      await guard();
      if (action) item.action=await action();
      await delay(700);
      const deadline=Date.now()+5000;
      let assessment;
      do {
        const context=await guard();
        const native=readNative(context.directory);
        const host=native.host, ack=native.hostAck;
        if (!native.available || native.engine?.status!=='ready' || !host || !ack) throw new Blocked('Selected QA conversation has no ready native host/request/receipt');
        const fresh=await python(path.join(__dirname,'native-embedding-matrix.py'), {
          desktop:host.parent,host:ack.host_window || native.engine.host_window,native:ack.native_window || native.engine.native_window,
          electron_pid:report.session.pid,native_pid:native.engine.pid,host_request:host }, ['--probe']);
        const visible=typeof expectedVisible==='function' ? expectedVisible(context) : expectedVisible;
        assessment=assess(host,ack,fresh,visible);
        if(id==='electron-menu-open' && !fresh.electron_menus?.length) assessment={ok:false,errors:[...assessment.errors,'Electron menu was not observed as a real native popup']};
        if(id==='electron-menu-close' && fresh.electron_menus?.length) assessment={ok:false,errors:[...assessment.errors,'Electron native menu remained open']};
        item.observation={renderer:context,host_request:host,invariants:ack.invariants,host_reason:ack.reason,fresh_user32:fresh,
          native_identity:{pid:native.engine.pid,runtime_id:native.engine.runtime_id,context_generation:native.engine.context_generation,active_directory:native.engine.active_directory}};
        if (assessment.ok) break;
        await delay(200);
      } while (Date.now()<deadline);
      item.status=assessment.ok?'passed':'failed'; item.errors=assessment.errors;
    } catch (error) { item.status=error instanceof Blocked?'blocked':'failed'; item.error=error.message; }
    item.finished_at=new Date().toISOString(); save();return item;
  };
  const inspectOs=async(pids,ports=[])=>python(path.join(REPO,'scripts/dev/diagnostic-native.py'),{pids,ports},['inspect']);
  const mainAction=async(code)=>main.evaluate(`(()=>{const {BrowserWindow,Menu}=require('electron');const w=BrowserWindow.fromId(${windowId});if(!w||w.isDestroyed())throw Error('Selected QA window disappeared');${code}})()`);
  const guard=async()=>{
    const actual=await main.evaluate(MAIN);
    validateReceipt(read(options.sessionReceipt),actual,options);
    const identity=await inspectOs([actual.pid]);
    if (report.session?.identity && !identityMatches(report.session.identity,identity.processes[String(actual.pid)])) throw new Blocked('Selected Electron process incarnation changed');
    const context=await renderer(page);
    if (!context.directory || context.project?.name!=='内部测试（可统一删除）') throw new Blocked('Select a prepared conversation in project 内部测试（可统一删除） before running the matrix');
    if (context.busy) throw new Blocked('Internal AI is busy; matrix refuses to disturb the active task');
    const native=readNative(context.directory);
    if (native.engine) {
      const nativeOs=await inspectOs([native.engine.pid]);
      if (!identityMatches(native.engine.process_identity,nativeOs.processes[String(native.engine.pid)])) throw new Blocked('Native process incarnation does not match its durable engine receipt');
      if (native.engine.active_directory && !samePath(native.engine.active_directory,context.directory)) throw new Blocked('Native runtime is still bound to another conversation');
      const key=path.resolve(context.directory).toLowerCase();
      const previous=nativeIdentities.get(key);
      if(previous)assertContinuity(previous,native.engine);
      else nativeIdentities.set(key,{pid:native.engine.pid,runtime_id:native.engine.runtime_id,process_identity:native.engine.process_identity});
    }
    return context;
  };
  const unique=async(locator,label)=>{ if(await locator.count()!==1) throw new Blocked(`${label}: expected one visible UI target; supply a selector in --config`); return locator; };
  const clickButton=async(key,pattern)=>{
    const locator=config[key]?page.locator(config[key]):page.getByRole('button',{name:pattern});
    await (await unique(locator,key)).click({timeout:3000});
  };
  const restoreConversation=async()=>{
    validateReceipt(read(options.sessionReceipt),await main.evaluate(MAIN),options);
    await page.keyboard.press('Escape');
    let current=await renderer(page);
    if(!samePath(current.directory,initialRenderer.directory)) {
      if(!config.returnSelector)throw Error('No unique selector is available to restore the initial QA conversation');
      await (await unique(page.locator(config.returnSelector),'restore initial conversation')).click();
      const deadline=Date.now()+10000;
      do {current=await renderer(page);if(samePath(current.directory,initialRenderer.directory))break;await delay(100);}while(Date.now()<deadline);
      if(!samePath(current.directory,initialRenderer.directory))throw Error('Initial QA conversation did not restore');
    }
    if(!current.slot) {
      const expand=config.paneToggle?page.locator(config.paneToggle):page.getByRole('button',{name:/^(打开仿真工作区|打开工作区|Open simulation workspace)$/i});
      if(await expand.count()===1)await expand.click();
      else throw Error('Initial open native panel could not be restored automatically');
    }
    report.conversation_restored=true;
  };
  try {
    const receipt=read(options.sessionReceipt);
    main=await inspector(options.mainPort);
    const state=await main.evaluate(MAIN); validateReceipt(receipt,state,options);
    const osState=await inspectOs([state.pid],[options.mainPort,options.cdpPort]);
    assertListener(osState,options.mainPort,state.pid); assertListener(osState,options.cdpPort,state.pid);
    report.session={pid:state.pid,identity:osState.processes[String(state.pid)],displays:state.displays};
    const {chromium}=require('playwright');
    browser=await chromium.connectOverCDP(`http://127.0.0.1:${options.cdpPort}`);
    const pages=browser.contexts().flatMap(c=>c.pages()).filter(p=>{
      try {const u=new URL(p.url());return u.hostname==='127.0.0.1'&&Number(u.port)===options.rendererPort&&(!options.sessionId||p.url().includes(`resumeSessionId=${encodeURIComponent(options.sessionId)}`));}catch{return false;}
    });
    if(pages.length!==1)throw new Blocked(`Ambiguous renderer (${pages.length}); use --session-id`);
    page=pages[0]; page.setDefaultTimeout(3000);
    const windows=state.windows.filter(w=>w.url===page.url());
    if(windows.length!==1)throw new Blocked('Renderer does not identify one BrowserWindow');
    windowId=windows[0].id; original=windows[0]; initialRenderer=await guard();
    if(!initialRenderer.slot)throw new Blocked('Open the prepared native view panel before running the matrix');
    report.navigation=await navigationTargets(page,initialRenderer,config);
    const baseline=await step('baseline',null,true);
    if(baseline.status!=='passed')throw new Blocked('Baseline host invariants must pass before moving the QA window');
    windowMutated=true;
    await step('window-move',()=>mainAction(`w.unmaximize();w.setBounds({...w.getBounds(),x:w.getBounds().x+24,y:w.getBounds().y+16});return w.getBounds();`),true);
    await step('window-resize',()=>mainAction(`w.setSize(Math.max(1000,w.getBounds().width-80),Math.max(700,w.getBounds().height-60));return w.getBounds();`),true);
    await step('window-maximize',()=>mainAction('w.maximize();return {maximized:w.isMaximized()};'),true);
    await step('window-unmaximize',()=>mainAction('w.unmaximize();return w.getBounds();'),true);
    await step('window-minimize',()=>mainAction('w.minimize();return {minimized:w.isMinimized()};'),false);
    await step('window-restore',()=>mainAction('w.restore();w.focus();return w.getBounds();'),true);
    // A real application Menu popup, rather than a synthetic DOM overlay.
    await step('electron-menu-open',()=>mainAction(`const menu=Menu.getApplicationMenu()?.items.find(i=>i.submenu)?.submenu;if(!menu)throw Error('Application menu unavailable');global.__nativeEmbeddingMatrixMenu=menu;setTimeout(()=>menu.popup({window:w,x:Math.max(20,w.getContentBounds().width-180),y:100}),0);return {scheduled:true};`),undefined);
    await step('electron-menu-close',()=>mainAction('global.__nativeEmbeddingMatrixMenu?.closePopup(w);delete global.__nativeEmbeddingMatrixMenu;return {closed:true};'),true);
    await step('model-picker-open',async()=>{await clickButton('modelPicker',/^(更换模型|切换模型|Change Model)$/i); await page.getByRole('dialog').waitFor({state:'visible'});},c=>!c.overlays.some(o=>o.overlapsSlot));
    await step('model-picker-close',async()=>{if(config.modelPickerClose)await page.locator(config.modelPickerClose).click();else await page.keyboard.press('Escape');await page.getByRole('dialog').waitFor({state:'hidden'});},true);
    const contextTarget=config.conversationContext? page.locator(config.conversationContext):page.getByRole('button',{name:/^(对话操作|会话操作|Session actions)$/i}).first();
    await step('conversation-context-open',async()=>{if(!await contextTarget.count())throw new Blocked('No conversation context-menu trigger visible');await contextTarget.click();await page.getByRole('menu').waitFor({state:'visible'});},c=>!c.overlays.some(o=>o.overlapsSlot));
    await step('conversation-context-close',()=>page.keyboard.press('Escape'),true);
    await step('pane-hide',()=>clickButton('paneToggle',/^(收起仿真工作区|收起工作区|Collapse simulation workspace)$/i),false);
    await step('pane-show',()=>clickButton('paneToggle',/^(打开仿真工作区|打开工作区|Open simulation workspace)$/i),true);
    for (const kind of ['conversation','project']) {
      const target=config.navigation?.[kind];
      if(!target?.selector || !target?.directory) {report.steps.push({id:`switch-${kind}`,status:'blocked',error:`--config navigation.${kind} must identify a second prepared QA conversation selector and directory`});continue;}
      await step(`switch-${kind}`,async()=>{await (await unique(page.locator(target.selector),`switch-${kind}`)).click();const deadline=Date.now()+10000;do{const c=await renderer(page);if(samePath(c.directory,target.directory))return {directory:c.directory};await delay(100);}while(Date.now()<deadline);throw Error('Navigation did not select the declared QA directory');},true);
      await step(`switch-${kind}-return`,async()=>{if(!config.returnSelector)throw new Blocked('--config returnSelector is required to restore the initial conversation');await (await unique(page.locator(config.returnSelector),'initial conversation')).click();const deadline=Date.now()+10000;do{const c=await renderer(page);if(samePath(c.directory,initialRenderer.directory))return {directory:c.directory};await delay(100);}while(Date.now()<deadline);throw Error('Navigation did not restore the original conversation');},true);
    }
    await step('native-context-position',async()=>{
      const c=await guard(),n=readNative(c.directory);await mainAction('w.focus();');
      const evidence=await python(path.join(__dirname,'native-embedding-matrix.py'),{desktop:n.host.parent,host:n.hostAck.host_window||n.engine.host_window,native:n.hostAck.native_window||n.engine.native_window,electron_pid:state.pid,native_pid:n.engine.pid,host_request:n.host},['--native-menu']);
      if(!evidence.native_menu?.ok)throw Error('Native popup position failed');return evidence.native_menu;
    },true);
    if(state.displays.length<2)report.steps.push({id:'cross-monitor',status:'skipped',reason:'Only one display detected; cross-monitor transition is not available'});
    else for(const display of state.displays) await step(`display-${display.id}`,()=>mainAction(`w.unmaximize();w.setBounds(${JSON.stringify({x:display.workArea.x+16,y:display.workArea.y+16,width:Math.min(1100,display.workArea.width-32),height:Math.min(760,display.workArea.height-32)})});return w.getBounds();`),true);
  } catch(error) {report.error=error.message;report.steps.push({id:'matrix-precondition',status:error instanceof Blocked?'blocked':'failed',error:error.message});}
  finally {
    if(main&&page&&initialRenderer&&windowMutated) {
      try {await restoreConversation();}
      catch(error){report.steps.push({id:'restore-conversation',status:'failed',error:error.message});}
    }
    if(main&&original&&windowMutated) {
      try {await mainAction(`global.__nativeEmbeddingMatrixMenu?.closePopup(w);delete global.__nativeEmbeddingMatrixMenu;w.restore();w.unmaximize();w.setBounds(${JSON.stringify(original.normalBounds)});${original.maximized?'w.maximize();':''}${original.minimized?'w.minimize();':''}return w.getBounds();`);report.window_restored=true;}
      catch(error){report.steps.push({id:'restore-window',status:'failed',error:error.message});}
    }
    if(browser)await browser.close().catch(()=>{});if(main)main.close();
  }
  report.steps.push(...MANUAL);report.finished_at=new Date().toISOString();save();
  const summary=summarize(report),lines=[`PartiCraft 原生嵌入矩阵：${summary.passed?'自动项通过':'未完成 / 失败'}`,...report.steps.map(s=>`${s.status.toUpperCase().padEnd(7)} ${s.id}${s.error||s.reason?': '+(s.error||s.reason):''}`),`计数：${JSON.stringify(summary.counts)}`,`JSON: ${path.join(options.out,'matrix.json')}`];
  fs.writeFileSync(path.join(options.out,'summary.txt'),lines.join('\n')+'\n');
  console.log(lines.join('\n'));return summary;
}

module.exports={args,assess,summarize,validateReceipt,assertContinuity,CHECKS,MANUAL,run,navigationTargets};
if(require.main===module)run(args(process.argv.slice(2))).then(result=>{if(!result.passed)process.exitCode=1;}).catch(error=>{console.error(error.message);process.exitCode=1;});
