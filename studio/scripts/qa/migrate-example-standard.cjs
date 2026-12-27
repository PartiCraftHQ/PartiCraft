/* Preserve original conversation evidence; import via the product's public ACP. */
const fs=require('node:fs'),path=require('node:path'),assert=require('node:assert/strict');
const {chromium}=require('playwright');
(async()=>{
 const base='artifacts/example-grasp',old=JSON.parse(fs.readFileSync(`${base}/workspace.json`,'utf8'));
 const b1=await chromium.connectOverCDP(old.cdp), b2=await chromium.connectOverCDP('http://127.0.0.1:9324');
 try{
  const p1=b1.contexts()[0].pages().find(p=>p.url().includes(old.marker));
  const original=await p1.evaluate(async id=>{const {acpExportSession}=await import('/src/acp/sessions.ts');const {acpChatSessionStore}=await import('/src/acp/chatSessionStore.ts');assertIdle=acpChatSessionStore.getSnapshot(id);if(assertIdle?.chatState!=='idle')throw Error('Original conversation is busy');return acpExportSession(id);},old.sessionId);
  fs.writeFileSync(`${base}/original-session-export.json`,original);
  const p2=b2.contexts()[0].pages().find(p=>p.url().startsWith('http://localhost:5173/'));assert(p2);
  const workspace=await p2.evaluate(async root=>{await window.electron.projects.open(root,'示例');return window.electron.projects.prepare(root);},old.project.rootPath);
  assert.notEqual(workspace.path,old.workspace.path);
  for(const folder of ['models','inputs','scripts','reports','results']){const from=path.join(old.workspace.path,folder),to=path.join(workspace.path,folder);if(fs.existsSync(from))fs.cpSync(from,to,{recursive:true,errorOnExist:true,force:false});}
  const portable=JSON.parse(original);portable.working_dir=workspace.path;
  // A session extension override contains the QA executable/ports. Let the
  // normal application apply its own current configured extensions instead.
  const overrides=portable.extension_data?.['enabled_extensions.v0'];
  if(overrides){assert(overrides.extensions.every(e=>e.bundled&&e.name==='mpm-solver-api'),'Do not discard user extension configuration');delete portable.extension_data['enabled_extensions.v0'];}
  const imported=await p2.evaluate(async input=>{const {getAcpClient}=await import('/src/acp/acpConnection.ts');return (await getAcpClient()).particraft.sessionImport_unstable({input});},JSON.stringify(portable));
  const sessionId=imported.sessionId;assert(sessionId);
  await p2.evaluate(async ({directory,id})=>{await window.electron.projects.bind(directory,id);}, {directory:workspace.path,id:sessionId});
  const marker=`example-standard-${sessionId}`;const url=`http://localhost:5173/?exampleProject=${marker}#/pair?resumeSessionId=${sessionId}`;
  const next={project:workspace.project,workspace,sessionId,marker,cdp:'http://127.0.0.1:9324',url,ownerPid:JSON.parse(fs.readFileSync(`${base}/standard-launch.json`,'utf8')).pid,createdAt:new Date().toISOString(),previousWorkspace:old.workspace.path};
  fs.writeFileSync(`${base}/workspace-isolated.json`,JSON.stringify(old,null,2));fs.writeFileSync(`${base}/workspace.json`,JSON.stringify(next,null,2));
  await p2.goto(url);await p2.locator('[data-testid=chat-input]').waitFor({timeout:60000});
  const applied=await p2.evaluate(async id=>{const {acpSetSessionProviderModel}=await import('/src/acp/providers.ts');return acpSetSessionProviderModel(id,'openai','deepseek-v4-pro','high');},sessionId);
  fs.writeFileSync(`${base}/standard-migration.json`,JSON.stringify({at:new Date().toISOString(),old,newWorkspace:next,imported,applied,originalPreserved:true,copiedFolders:['models','inputs','scripts','reports','results'],copiedQaServices:false},null,2));console.log(JSON.stringify({sessionId,workspace:workspace.path,applied}));
 }finally{await b1.close();await b2.close();}
})().catch(e=>{console.error(e);process.exitCode=1;});
