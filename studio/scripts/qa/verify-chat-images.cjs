/* Actual chat-image acceptance. No messages, example cases or model edits. */
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const { execFileSync } = require('node:child_process');
const { chromium } = require('playwright');
const repo = path.resolve(__dirname, '../..');
const option = name => { const i = process.argv.indexOf(name); return i >= 0 ? process.argv[i + 1] : undefined; };
const ownerPid = Number(option('--owner-pid'));
const nativePid = Number(option('--native-pid'));
const nativeMenus = process.argv.includes('--native-menus');
assert.ok(Number.isInteger(ownerPid) && ownerPid > 0, 'Pass the verified private Electron owner PID.');
assert.ok(Number.isInteger(nativePid) && nativePid > 0, 'Pass the verified private native PID.');
const qaPath = option('--qa') || path.join(repo, 'artifacts/native-modeling-efficiency/engineering-foundation/qa-window.json');
const qa = JSON.parse(fs.readFileSync(qaPath, 'utf8'));
const output = option('--out') || path.join(repo, `artifacts/engineering-workspace/chat-images-${Date.now()}.json`);
assert.ok(!fs.existsSync(output), 'Preserve earlier acceptance evidence.');
const report = { passed: false, qa: { sessionId: qa.sessionId, directory: qa.directory }, ownerPid, nativePid,
  nativeMenus, startedAt: new Date().toISOString(), boundaries: [] };
const python = path.join(repo, '.local/tools/python-builder/python.exe');
const helper = (action, args = []) => JSON.parse(execFileSync(python,
  ['-X', 'utf8', path.join(__dirname, 'chat-image-native.py'), action, '--owner-pid', String(ownerPid), ...args],
  { encoding: 'utf8', windowsHide: true, timeout: 8000 }));
let browser;
(async () => {
  browser = await chromium.connectOverCDP(qa.cdp);
  const page = browser.contexts()[0].pages().find(p => p.url().includes(qa.marker));
  assert.ok(page && page.url().includes(`resumeSessionId=${qa.sessionId}`), 'Only the private QA conversation may be inspected.');
  if (nativeMenus) await page.bringToFront();
  const owner = helper(nativeMenus ? 'identify' : 'inspect');
  report.owner = owner;
  const state = await page.evaluate(async qa => {
    const { acpChatSessionStore } = await import('/src/acp/chatSessionStore.ts');
    const chat = acpChatSessionStore.getSnapshot(qa.sessionId);
    const responses = (chat?.messages || []).flatMap(m => m.content || []).filter(p => p.type === 'toolResponse')
      .map(p => p.toolResult?.value || p.toolResult).filter(Boolean);
    return { chatState: chat?.chatState, activePrompt: Boolean(chat?.activePromptAttemptId), devicePixelRatio:window.devicePixelRatio,
      native: (await window.electron.geometry.state(qa.directory)).engine,
      diagnosticReceipts: responses.filter(r => r.structuredContent?.image_presentation === 'diagnostic' ||
        r.content?.some(c => c._meta?.['particraft/presentation'] === 'diagnostic')).length,
      deliverableReceipts: responses.filter(r => r.structuredContent?.image_presentation === 'deliverable' ||
        r.content?.some(c => c._meta?.['particraft/presentation'] === 'deliverable')).length,
      images: [...document.querySelectorAll('.assistant .image-preview')].filter(e => e.getBoundingClientRect().width > 0)
        .map(e => { const img = e.querySelector('button > img'); if (!img) return null;
          const box = img.getBoundingClientRect(), container = e.getBoundingClientRect();
          const chat = e.closest('.agent-message-bubble, .particraft-message, [data-testid="tool-activity-group"]');
          const style = getComputedStyle(img);
          return { presentation:e.dataset.imagePresentation, source:e.dataset.imageSource,
            natural:[img.naturalWidth,img.naturalHeight], centered:Math.abs((box.left+box.right-container.left-container.right)/2)<3,
            chatWidth:chat?.getBoundingClientRect().width, containerWidth:container.width,
            border:['Top','Right','Bottom','Left'].map(side => ({width:parseFloat(style[`border${side}Width`]),
              style:style[`border${side}Style`], color:style[`border${side}Color`]})),
            themeBorderColor:style.getPropertyValue('--color-border-primary').trim(),
            width:box.width, height:box.height }; }).filter(Boolean),
    };
  }, qa);
  report.ownerAfter = helper(nativeMenus ? 'identify' : 'inspect', ['--creation', owner.creation]);
  report.state = state;
  if (!state.diagnosticReceipts) report.boundaries.push('This actual session contains no tagged diagnostic image receipt; diagnostic hiding has unit coverage but was not exercised by this live turn.');
  assert.equal(state.chatState, 'idle', 'Wait for actual Agent completion before image interaction.');
  assert.equal(state.activePrompt, false);
  assert.equal(state.native?.pid, nativePid);
  assert.equal(state.native?.active_directory, qa.directory);
  assert.ok(state.images.length, 'The actual Agent must deliver at least one visible image.');
  assert.ok(state.images.every(image => image.presentation === 'deliverable' && image.centered), 'Assistant images must be centered deliverables.');
  assert.ok(state.images.every(image => image.chatWidth > 0 && image.width <= image.chatWidth / 2 + 1 &&
    image.width <= image.containerWidth / 2 + 1), 'Deliverable image boxes must occupy at most half of their actual chat content container.');
  assert.ok(state.devicePixelRatio > 0 && state.images.every(image => image.border.every(side =>
    side.width > 0 && side.width * state.devicePixelRatio >= .99 && side.style === 'solid' &&
    side.color !== 'transparent' && side.color !== 'rgba(0, 0, 0, 0)')), 'Deliverable images must have a visible computed border on every side.');
  const normalized = source => String(source || '').replaceAll('\\','/').replace(/^.*?\/(reports|models|results|inputs)\//i, '$1/').toLowerCase();
  const sources = state.images.map(image => normalized(image.source)).filter(Boolean);
  assert.equal(new Set(sources).size, sources.length, 'Do not repeat a tool delivery again in the final Markdown answer.');
  const candidate = state.images.find(image => /(?:^|[\\/])reports[\\/].*\.png$/i.test(image.source || ''));
  assert.ok(candidate, 'A real local report PNG is required to test native copy/reveal.');
  const expectedFile = path.resolve(qa.directory, candidate.source);
  const relative = path.relative(path.join(qa.directory, 'reports'), expectedFile);
  assert.ok(relative && !relative.startsWith('..') && !path.isAbsolute(relative) && fs.existsSync(expectedFile));
  const wrappers = page.locator('.assistant .image-preview:visible');
  let selected;
  for (let i=0;i<await wrappers.count();i++) if ((await wrappers.nth(i).getAttribute('data-image-source')) === candidate.source) {
    selected = wrappers.nth(i).locator('button > img'); break;
  }
  assert.ok(selected);
  if (nativeMenus) await selected.scrollIntoViewIfNeeded();
  fs.mkdirSync(path.dirname(output), { recursive: true });
  await page.screenshot({ path: output.replace(/\.json$/, '.png') });
  if (nativeMenus) {
    await selected.click({ button: 'right' });
    await new Promise(resolve => setTimeout(resolve, 250));
    report.copyMenu = helper('choose', ['--creation', owner.creation, '--label', '复制图片']);
    report.clipboard = helper('clipboard', ['--creation', owner.creation,
      '--sequence', String(report.copyMenu.clipboard_sequence_before), '--expected-file', expectedFile, '--project-root', qa.directory]);
    await selected.click({ button: 'right' });
    await new Promise(resolve => setTimeout(resolve, 250));
    report.revealMenu = helper('choose', ['--creation', owner.creation, '--label', '在文件夹中显示']);
    await new Promise(resolve => setTimeout(resolve, 800));
    const ps = `[Console]::InputEncoding = [System.Text.Encoding]::UTF8
[Console]::OutputEncoding = [System.Text.UTF8Encoding]::new($false)
$OutputEncoding = [Console]::OutputEncoding
$request = [Console]::In.ReadToEnd() | ConvertFrom-Json
$target = [IO.Path]::GetFullPath($request.target)
$folder = [IO.Path]::GetDirectoryName($target)
$shell = New-Object -ComObject Shell.Application
$found = @($shell.Windows() | ForEach-Object {
  try { if ($_.Document.Folder.Self.Path -eq $folder) {
    $chosen = @($_.Document.SelectedItems() | ForEach-Object { $_.Path })
    [pscustomobject]@{ folder=$folder; targetSelected=($chosen -contains $target) }
  }} catch {}
})
@{matches=$found} | ConvertTo-Json -Depth 4 -Compress`;
    report.explorer = JSON.parse(execFileSync('powershell.exe', ['-STA','-NoProfile','-EncodedCommand',Buffer.from(ps,'utf16le').toString('base64')],
      {input:JSON.stringify({target:expectedFile}),encoding:'utf8',windowsHide:true,timeout:8000}));
    assert.ok(report.explorer.matches.some(item => item.targetSelected), 'Explorer must show and select the actual authorized report.');
  } else report.boundaries.push('Native menu selection, clipboard and Explorer were not exercised; run with --native-menus only after verifying private foreground ownership.');
  report.passed=true;
})().catch(error => { report.error=error.stack||String(error);process.exitCode=1; })
.finally(async()=>{
  report.completedAt=new Date().toISOString();
  fs.mkdirSync(path.dirname(output),{recursive:true}); fs.writeFileSync(output,JSON.stringify(report,null,2));
  if(browser)await browser.close();
  console.log(JSON.stringify({passed:report.passed,report:output,boundaries:report.boundaries,error:report.error}));
});
