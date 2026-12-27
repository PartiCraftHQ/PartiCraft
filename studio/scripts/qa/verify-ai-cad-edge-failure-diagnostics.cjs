/* Real internal-Agent acceptance for actionable fillet failure diagnostics. */
const { chromium } = require('@playwright/test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');

const prompt = [
  '请只做 Abaqus 圆角失败诊断回归，不提交求解，不调用 MPM/YAML 脚本工具。',
  '选择 Abaqus 2024，第一次调用 create_cad_feature_graph 创建标题“圆角失败诊断回归”：body 是 size=[0.1,0.1,0.1] 的盒，round 是 kind=fillet、input=body、parameters={radius:0.2}，result=round，mesh_size=0.03。',
  '这个半径故意过大。收到错误后不要原样重复；读取错误中的特征 id、半径、边数量和修复建议，只把 radius 改为 0.01 后重试一次。第二次成功后立即停止。',
  '不要调用旧的 create_fem_model、run_project_script，也不要绕过几何内核。',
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
  await hub.getByRole('button', { name: '求解器', exact: true }).click();
  await page.getByText('Abaqus 2024', { exact: true }).last().click();
  await hub.getByTestId('chat-input').fill(prompt);
  await hub.getByRole('button', { name: '发送', exact: true }).click();
  await page.waitForURL(/resumeSessionId=/);
  const sessionId = new URLSearchParams(page.url().split('?')[1]).get('resumeSessionId');
  await page.waitForFunction(async (id) => {
    const sessions = await import('/src/acp/sessions.ts');
    const conversation = JSON.parse(await sessions.acpExportSession(id));
    return conversation.conversation.flatMap((message) => message.content || [])
      .filter((content) => content.type === 'toolRequest' && content.toolCall?.value?.name?.endsWith('__create_cad_feature_graph')).length >= 2;
  }, sessionId, { timeout: 240_000, polling: 500 });
  await page.getByRole('button', { name: '停止', exact: true }).waitFor({ state: 'hidden', timeout: 300_000 });
  // The UI can hide the stop button as soon as the model emits its last
  // request, before ACP has persisted the matching tool response.  Wait for
  // the durable success response before taking the snapshot used by QA.
  await page.waitForFunction(async (id) => {
    const sessions = await import('/src/acp/sessions.ts');
    const conversation = JSON.parse(await sessions.acpExportSession(id));
    const content = conversation.conversation.flatMap((message) => message.content || []);
    const creates = content.filter((item) => item.type === 'toolRequest' && item.toolCall?.value?.name?.endsWith('__create_cad_feature_graph'));
    return creates.length >= 2 && content.some((item) => item.type === 'toolResponse' && item.toolResult?.value?.structuredContent?.feature_file);
  }, sessionId, { timeout: 300_000, polling: 500 });
  const report = await page.evaluate(async (id) => {
    const sessions = await import('/src/acp/sessions.ts');
    const content = JSON.parse(await sessions.acpExportSession(id)).conversation.flatMap((message) => message.content || []);
    return { directory: (await sessions.acpGetSessionListItem(id)).workingDir,
      calls: content.filter((item) => item.type === 'toolRequest').map((item) => item.toolCall.value),
      responses: content.filter((item) => item.type === 'toolResponse').map((item) => item.toolResult.value) };
  }, sessionId);
  const creates = report.calls.filter((item) => item.name.endsWith('__create_cad_feature_graph'));
  assert.equal(creates.length, 2, '内部 Agent 没有在诊断后只重试一次');
  assert.equal(creates[0].arguments?.model?.features?.find((item) => item.id === 'round')?.parameters?.radius, 0.2);
  assert.equal(creates[1].arguments?.model?.features?.find((item) => item.id === 'round')?.parameters?.radius, 0.01);
  const errorResponse = report.responses.find((item) => {
    const text = JSON.stringify(item);
    return text.includes('圆角特征 round 无法生成') && text.includes('缩小 radius');
  });
  assert.ok(errorResponse, '内部 Agent 没有收到可执行的圆角失败诊断');
  const successResponse = report.responses.find((item) => item?.structuredContent?.feature_file);
  assert.ok(successResponse, '修正半径后没有生成 feature_file');
  assert.ok(successResponse.structuredContent.mesh_manifest_file, '修正半径后没有生成 mesh manifest');
  const meshPath = fs.readdirSync(path.join(report.directory, 'models'))
    .filter((name) => name.endsWith('.mesh.json'))
    .map((name) => path.join(report.directory, 'models', name))
    .find((candidate) => JSON.parse(fs.readFileSync(candidate, 'utf8')).element_blocks?.length);
  assert.ok(meshPath, '修正半径后没有生成网格文件');
  const mesh = JSON.parse(fs.readFileSync(meshPath, 'utf8'));
  assert.equal(mesh.quality?.non_positive, 0);
  assert.ok(!report.calls.some((item) => item.name.endsWith('__create_fem_model') || item.name.endsWith('__run_project_script')),
    '内部 Agent 错误调用了旧兼容工具或脚本');
  const outputPath = path.resolve(__dirname, '../../artifacts/ai-cad-edge-failure-diagnostics');
  fs.mkdirSync(outputPath, { recursive: true });
  fs.writeFileSync(path.join(outputPath, 'report.json'), JSON.stringify({ sessionId, directory: report.directory,
    calls: creates.map((item) => item.arguments?.model?.features?.find((feature) => feature.id === 'round')?.parameters),
    quality: mesh.quality }, null, 2));
  console.log(JSON.stringify({ passed: true, sessionId, directory: report.directory,
    nonPositive: mesh.quality?.non_positive }));
  await browser.close();
  browser = undefined;
})().catch((error) => { console.error(error); browser?.close().catch(() => {}); process.exitCode = 1; });
