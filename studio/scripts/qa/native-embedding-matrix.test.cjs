const assert = require('node:assert/strict');
const path = require('node:path');
const test = require('node:test');
const {args,assess,summarize,validateReceipt,assertContinuity,CHECKS,MANUAL,navigationTargets} = require('./native-embedding-matrix.cjs');
const root=path.resolve(__dirname,'../..');
const output=path.resolve(root,'../control/work/V2-04/unit-output-does-not-exist');
const snapshot=()=>({host:{request_id:'request-1'},ack:{request_id:'request-1',invariants:{schema:'particraft-native-embedding/v1',request_id:'request-1',ok:true,violations:[],expected_visible:true,checks:Object.fromEntries(CHECKS.map(key=>[key,{ok:true}]))}},fresh:{ok:true,expected_visible:true}});

test('all required host checks and independent fresh evidence must pass',()=>{
  const {host,ack,fresh}=snapshot();assert.deepEqual(assess(host,ack,fresh,true),{ok:true,errors:[]});
});
test('old request receipts cannot validate a new placement',()=>{
  const {host,ack,fresh}=snapshot();host.request_id='new';assert.equal(assess(host,ack,fresh,true).ok,false);
});
test('missing checker is never interpreted as success',()=>{
  const {host,ack,fresh}=snapshot();delete ack.invariants;const result=assess(host,ack,fresh,true);
  assert.equal(result.ok,false);assert.ok(result.errors.includes('host invariant checker unavailable'));
});
test('each individual missing or failed invariant fails the matrix',()=>{
  for(const key of CHECKS){const {host,ack,fresh}=snapshot();ack.invariants.checks[key]={ok:false};assert.equal(assess(host,ack,fresh,true).ok,false,key);delete ack.invariants.checks[key];assert.equal(assess(host,ack,fresh,true).ok,false,key);}
});
test('fresh Win32 failure cannot be covered by a retained passing receipt',()=>{
  const {host,ack,fresh}=snapshot();fresh.ok=false;assert.equal(assess(host,ack,fresh,true).ok,false);
});
test('minimization and overlapping overlays require a hidden native surface',()=>{
  const {host,ack,fresh}=snapshot();assert.equal(assess(host,ack,fresh,false).ok,false);
  ack.invariants.expected_visible=false;fresh.expected_visible=false;assert.equal(assess(host,ack,fresh,false).ok,true);
});
test('unknown/contradictory overall invariant state fails',()=>{
  const {host,ack,fresh}=snapshot();delete ack.invariants.ok;assert.equal(assess(host,ack,fresh,true).ok,false);
  ack.invariants.ok=true;ack.invariants.violations=['owner'];assert.equal(assess(host,ack,fresh,true).ok,false);
});
test('blocked or failed steps prevent automated completion',()=>{
  for(const status of ['failed','blocked']){const result=summarize({steps:[{status:'passed'},{status}],output});assert.equal(result.passed,false);assert.equal(result.automated_complete,false);assert.equal(result.counts[status],1);}
});
test('manual DPI checks remain explicitly uncompleted after automatic passes',()=>{
  const result=summarize({steps:[{status:'passed'},...MANUAL],output});assert.equal(result.passed,true);assert.equal(result.manual_complete,false);assert.equal(result.counts.manual,3);
  assert.deepEqual(MANUAL.map(s=>s.id),['system-dpi-125','system-dpi-150','system-dpi-200']);
});
test('zero executed checks never reports a pass',()=>{assert.equal(summarize({steps:[{status:'manual'}],output}).passed,false);});
test('CLI rejects unsafe output paths and invalid ports',()=>{
  assert.throws(()=>args(['--out',path.join(root,'artifacts/matrix')]));
  assert.throws(()=>args(['--out',output,'--main-port','0']));
  assert.throws(()=>args(['--out',output,'--cdp-port','65536']));
  assert.throws(()=>args(['--out',output,'--unknown','x']));
  assert.equal(args(['--out',output]).mainPort,9327);
});
test('review receipt must select this data directory and Electron PID',()=>{
  const receipt={electron:123,data:path.join(root,'.local/data')};
  const main={pid:123,cwd:path.join(root,'apps/studio'),executable:path.join(root,'node_modules/electron/dist/electron.exe'),cdpPort:9427};
  assert.doesNotThrow(()=>validateReceipt(receipt,main,{cdpPort:9427}));
  assert.throws(()=>validateReceipt({...receipt,data:'C:/unrelated'},main,{cdpPort:9427}));
  assert.throws(()=>validateReceipt(receipt,{...main,pid:124},{cdpPort:9427}));
  assert.throws(()=>validateReceipt(receipt,main,{cdpPort:9222}));
});
test('explicit navigation selectors are retained without replacement',async()=>{
  const config={returnSelector:'#original',navigation:{conversation:{selector:'#other',directory:'C:/qa/other'},project:{selector:'#second',directory:'C:/qa/second'}}};
  const result=await navigationTargets({evaluate:async()=>[]},{sessionId:'a',project:{rootPath:'C:/qa'}},config);
  assert.equal(result.returnSelector,'#original');assert.equal(result.navigation.conversation.selector,'#other');assert.equal(result.navigation.project.selector,'#second');
});
test('window and overlay steps cannot accept a restarted or replaced native runtime',()=>{
  const native={pid:42,runtime_id:'r1',process_identity:{created_token:'one',executable:'C:/qa/particraft-native.exe'}};
  assert.doesNotThrow(()=>assertContinuity(native,{...native,context_generation:9}));
  assert.throws(()=>assertContinuity(native,{...native,pid:43}));
  assert.throws(()=>assertContinuity(native,{...native,runtime_id:'r2'}));
  assert.throws(()=>assertContinuity(native,{...native,process_identity:{...native.process_identity,created_token:'two'}}));
});
