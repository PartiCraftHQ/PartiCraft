/*
 * Real internal-Agent acceptance for the open Abaqus deck editor.
 * The model must create a full keyword deck, inspect it, make one explicit
 * local edit, and inspect the immutable revision.  Adapter-only calls are not
 * accepted as evidence for this workflow.
 */
const { chromium } = require('@playwright/test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');

const prompt = [
  '请只做 Abaqus 输入文件前处理回归，不提交求解。',
  '必须使用完整的 create_abaqus_input 工具创建一个可读的开放式 .inp：用 *PART、*ASSEMBLY、*INSTANCE 组织一个实体块，并保留 *NSET、*ELSET、*SURFACE、*AMPLITUDE、*MATERIAL、*ELASTIC、*NODE、*ELEMENT、*SOLID SECTION、*STEP、*STATIC、*BOUNDARY、*OUTPUT 和一个自定义注释块；不要调用旧的 create_fem_model。',
  '创建后调用 inspect_abaqus_input 确认关键字结构。然后只用 edit_abaqus_input 做一次局部编辑，把 *STATIC 的数据改成 0.02, 2.0，并追加一个 *CONTACT 块；不要重写整份 deck。',
  '编辑成功后再次调用 inspect_abaqus_input，报告 revision_of、修改前后关键字和行号 diff，说明未知关键字和注释仍然保留。不要提交作业。',
].join('');

let browser;
(async () => {
  browser = await chromium.connectOverCDP('http://127.0.0.1:9222');
  const page = browser.contexts()[0].pages().find((candidate) => candidate.url().includes('5173'));
  assert.ok(page, '没有找到正在运行的 PartiCraft 窗口');
  page.setDefaultTimeout(30_000);
  await page.goto('http://localhost:5173/#/');
  await page.getByTestId('project-new-chat').waitFor();
  const hub = page.getByTestId('project-new-chat');
  await hub.getByRole('button', { name: '求解器' }).click();
  await page.getByRole('dialog').getByText('Abaqus 2024', { exact: true }).click();
  await hub.getByTestId('chat-input').fill(prompt);
  await hub.getByRole('button', { name: '发送', exact: true }).click();
  await page.waitForURL(/resumeSessionId=/);
  const sessionId = new URLSearchParams(page.url().split('?')[1]).get('resumeSessionId');
  await page.waitForFunction(async (id) => {
    const sessions = await import('/src/acp/sessions.ts');
    const conversation = JSON.parse(await sessions.acpExportSession(id));
    return conversation.conversation.flatMap((message) => message.content || [])
      .some((content) => content.type === 'toolRequest' && content.toolCall?.value?.name?.endsWith('__edit_abaqus_input'));
  }, sessionId, { timeout: 180_000, polling: 500 });
  await page.getByRole('button', { name: '停止', exact: true }).waitFor({ state: 'hidden', timeout: 300_000 });

  const report = await page.evaluate(async (id) => {
    const sessions = await import('/src/acp/sessions.ts');
    const session = await sessions.acpGetSessionListItem(id);
    const conversation = JSON.parse(await sessions.acpExportSession(id));
    const content = conversation.conversation.flatMap((message) => message.content || []);
    return {
      directory: session.workingDir,
      calls: content.filter((item) => item.type === 'toolRequest').map((item) => item.toolCall.value),
      responses: content.filter((item) => item.type === 'toolResponse').map((item) => item.toolResult.value),
      workflow: await window.electron.workflow.read(session.workingDir),
    };
  }, sessionId);
  const call = (suffix) => report.calls.find((item) => item.name.endsWith(`__${suffix}`));
  assert.ok(call('create_abaqus_input'), '内部 Agent 没有创建完整 Abaqus deck');
  assert.ok(call('inspect_abaqus_input'), '内部 Agent 没有在编辑前检查 deck');
  const editCalls = report.calls.filter((item) => item.name.endsWith('__edit_abaqus_input'));
  assert.ok(editCalls.length >= 1, '内部 Agent 没有调用局部 Abaqus 编辑工具');
  assert.ok(editCalls.some((item) => item.arguments?.operations?.some((operation) => operation.action === 'replace' && operation.keyword === 'STATIC')), '编辑没有局部替换 STATIC');
  const editResponse = report.responses.find((item) => item?.structuredContent?.diff?.schema_version === 'abaqus-deck-diff/v1' && item.structuredContent.diff.changed_keywords.some((keyword) => keyword.startsWith('CONTACT')))
    || report.responses.find((item) => item?.structuredContent?.diff?.schema_version === 'abaqus-deck-diff/v1');
  assert.ok(editResponse, '编辑工具没有返回结构化 diff');
  assert.ok(report.calls.filter((item) => item.name.endsWith('__inspect_abaqus_input')).length >= 2 || editResponse.structuredContent.inspection?.semantic, '编辑后没有返回新版本结构检查');
  assert.ok(editResponse.structuredContent.diff.changed_keywords.includes('STATIC'));
  assert.ok(editResponse.structuredContent.diff.changed_keywords.some((keyword) => keyword.startsWith('CONTACT')), 'diff 没有记录 CONTACT 类关键字');
  assert.equal(editResponse.structuredContent.diff.impact?.schema_version, 'abaqus-deck-impact/v1', 'diff 没有返回影响分析');
  assert.ok(editResponse.structuredContent.diff.impact.affected_families.includes('analysis_step'), '影响分析没有标记分析步');
  assert.ok(editResponse.structuredContent.diff.impact.affected_families.includes('contact'), '影响分析没有标记接触');
  const structuredInspect = report.responses.filter((item) => item?.structuredContent?.blocks?.length);
  assert.ok(structuredInspect.some((item) => item.structuredContent.blocks.some((block) => block.context?.startsWith('step:'))), 'inspect 没有返回分析步上下文');
  assert.ok(structuredInspect.some((item) => item.structuredContent.blocks.some((block) => block.family === 'material')), 'inspect 没有返回材料关键字族');
  assert.ok(structuredInspect.some((item) => item.structuredContent.semantic?.parts?.length), 'inspect 没有返回 Part 语义');
  assert.ok(structuredInspect.some((item) => item.structuredContent.semantic?.instances?.length), 'inspect 没有返回 Instance 语义');
  assert.ok(structuredInspect.some((item) => item.structuredContent.semantic?.sets?.length >= 2), 'inspect 没有返回集合语义');
  const inputFiles = fs.readdirSync(path.join(report.directory, 'inputs')).filter((name) => name.endsWith('.json'));
  const revisions = inputFiles.map((name) => JSON.parse(fs.readFileSync(path.join(report.directory, 'inputs', name), 'utf8')));
  const revisedDeck = revisions.find((item) => item.revision_of);
  const originalDeck = revisions.find((item) => !item.revision_of);
  assert.ok(originalDeck && revisedDeck, '项目中没有找到原始和局部编辑版本');
  const hasContact = (deck) => deck.split(/\r?\n/).some((line) => line.trim().toUpperCase().startsWith('*CONTACT'));
  assert.equal(hasContact(originalDeck.deck), false, '初始 deck 不应提前包含 CONTACT');
  assert.equal(hasContact(revisedDeck.deck), true, '局部编辑版本没有保存 CONTACT 类关键字');
  assert.equal(report.workflow.solver.adapter, 'abaqus');
  const outputPath = path.resolve(__dirname, '../../artifacts/ai-abaqus-deck-edit');
  fs.mkdirSync(outputPath, { recursive: true });
  fs.writeFileSync(path.join(outputPath, 'report.json'), JSON.stringify({
    sessionId, directory: report.directory, workflow: report.workflow,
    calls: report.calls.map(({ name, arguments: args }) => ({ name, arguments: args })),
    editDiff: editResponse.structuredContent.diff,
  }, null, 2));
  console.log(JSON.stringify({ passed: true, sessionId, directory: report.directory,
    createCalls: report.calls.filter((item) => item.name.endsWith('__create_abaqus_input')).length,
    editCalls: report.calls.filter((item) => item.name.endsWith('__edit_abaqus_input')).length }));
  await browser.close();
  browser = undefined;
})().catch((error) => {
  console.error(error);
  browser?.close().catch(() => {});
  process.exitCode = 1;
});
