/*
 * Real internal-Agent acceptance for the CAD/Abaqus tool chain.
 *
 * This deliberately drives the same UI path a user uses.  It does not call
 * StudioAdapter or the MCP process directly: the configured model receives a
 * natural-language request, discovers the live tool schema, calls the tools,
 * and its persisted ACP transcript is inspected afterwards.
 *
 * Prerequisites: Tianix running with CDP on 9222 and a configured provider.
 */
const { chromium } = require('@playwright/test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');

const compatibility = process.env.TIANIX_AI_CAD_COMPAT === '1';
let browser;
const prompt = compatibility
  ? '请做一次 Abaqus 几何工具兼容性回归，只创建一个边长 0.12 米的方盒，不提交求解。为了测试旧版 Agent 负载兼容，请在 create_cad_feature_graph 的 features 中刻意使用 type="box"（不要使用 kind），并把 size=[0.12,0.12,0.12] 直接放在 feature 顶层（不要放 parameters）；这是有意的兼容测试。调用成功后读取工作流确认模型文件已保存，不要重复调用。'
  : [
      '请只做 Abaqus 前处理验收，不提交求解。',
      '创建一个 0.4×0.2×0.1 米的长方体底座，在 (0.2,0.1) 处创建半径 0.04 米、沿 z 轴贯穿厚度的圆孔，用真实参数化布尔差集和精确 Abaqus 体网格生成。',
      '不要用包围盒替代；生成后读取工作流确认文件已经保存，并截取一次右侧几何视图进行检查。',
      '如果工具返回校验错误，先按错误中的字段和示例修正当前 JSON，最多重试一次，不能原样重复调用；最后报告真实工具调用和生成文件。',
    ].join('');

(async () => {
  browser = await chromium.connectOverCDP('http://127.0.0.1:9222');
  const page = browser.contexts()[0].pages().find((candidate) => candidate.url().includes('5173'));
  assert.ok(page, '没有找到正在运行的 PartiCraft 窗口');
  page.setDefaultTimeout(30_000);
  await page.goto('http://localhost:5173/#/');
  await page.getByTestId('project-new-chat').waitFor();

  // Keep the test independent of the currently selected solver.
  const hub = page.getByTestId('project-new-chat');
  await hub.getByRole('button', { name: '求解器' }).click();
  await page.getByRole('dialog').getByText('Abaqus 2024', { exact: true }).click();
  await hub.getByTestId('chat-input').fill(prompt);
  await hub.getByRole('button', { name: '发送', exact: true }).click();
  await page.waitForURL(/resumeSessionId=/);
  const sessionId = new URLSearchParams(page.url().split('?')[1]).get('resumeSessionId');
  // The stop button is mounted lazily.  Wait for the ACP transcript to show
  // the real geometry call before treating its disappearance as completion.
  await page.waitForFunction(async (id) => {
    const sessions = await import('/src/acp/sessions.ts');
    const conversation = JSON.parse(await sessions.acpExportSession(id));
    return conversation.conversation.flatMap((message) => message.content || [])
      .some((content) => content.type === 'toolRequest' && content.toolCall?.value?.name?.endsWith('__create_cad_feature_graph'));
  }, sessionId, { timeout: 120_000, polling: 500 });
  await page.getByRole('button', { name: '停止', exact: true }).waitFor({ state: 'hidden', timeout: 240_000 });

  const report = await page.evaluate(async (id) => {
    const sessions = await import('/src/acp/sessions.ts');
    const session = await sessions.acpGetSessionListItem(id);
    const conversation = JSON.parse(await sessions.acpExportSession(id));
    const calls = conversation.conversation.flatMap((message) => message.content || [])
      .filter((content) => content.type === 'toolRequest')
      .map((content) => content.toolCall.value);
    const responses = conversation.conversation.flatMap((message) => message.content || [])
      .filter((content) => content.type === 'toolResponse')
      .map((content) => content.toolResult.value);
    return {
      directory: session.workingDir,
      calls,
      responses,
      workflow: await window.electron.workflow.read(session.workingDir),
      conversation,
    };
  }, sessionId);

  const createCalls = report.calls.filter((call) => call.name.endsWith('__create_cad_feature_graph'));
  assert.ok(createCalls.length >= 1, '内部 Agent 没有调用 create_cad_feature_graph');
  assert.ok(createCalls.some((call) => call.arguments?.model?.features?.length), '几何工具调用没有真实 features');
  if (compatibility) {
    const feature = createCalls[0].arguments.model.features[0];
    assert.equal(feature.type, 'box', '兼容回归没有发出 type 字段');
    assert.equal('kind' in feature, false, '兼容回归不应把 type 改回 kind');
    assert.deepEqual(feature.size, [0.12, 0.12, 0.12], '兼容回归没有发出扁平 size');
  }
  const graphResponse = report.responses.find((result) => result?.structuredContent?.feature_file);
  assert.ok(graphResponse, '内部 Agent 的几何工具没有返回成功的 feature_file');
  assert.equal(report.workflow.solver.adapter, 'abaqus');
  const files = fs.readdirSync(path.join(report.directory, 'models'));
  assert.ok(files.some((asset) => asset.endsWith('.feature.json')), '项目 models 中没有特征图');
  assert.ok(files.some((asset) => asset.endsWith('.mesh.json')), '项目 models 中没有网格元数据');
  assert.ok(files.some((asset) => asset.endsWith('.mesh.manifest.json')), '项目 models 中没有 mesh manifest');
  assert.ok(graphResponse.structuredContent.mesh_manifest_file, '几何工具没有返回 mesh_manifest_file');
  const manifestPath = path.join(report.directory, graphResponse.structuredContent.mesh_manifest_file);
  assert.ok(fs.existsSync(manifestPath), 'mesh manifest 文件不存在');
  const meshManifest = JSON.parse(fs.readFileSync(manifestPath, 'utf8'));
  assert.equal(meshManifest.schema_version, 'particraft-mesh-manifest/v1');
  assert.ok(meshManifest.assembly?.parts?.length >= 1, '普通 CAD 结果没有生成 PART 清单');
  assert.ok(meshManifest.assembly?.instances?.length >= 1, '普通 CAD 结果没有生成 identity INSTANCE 清单');
  assert.ok(meshManifest.mesh.mesh_controls && Array.isArray(meshManifest.mesh.mesh_controls));
  assert.ok(meshManifest.assets.mesh_json?.sha256, 'mesh manifest 没有记录 mesh.json 哈希');
  assert.ok(meshManifest.assets.mesh_input?.sha256, 'mesh manifest 没有记录可复用网格输入哈希');

  const failedCaptureCalls = report.calls.filter((call) => call.name.endsWith('__capture_view'));
  // A geometry correction may legitimately capture the revised model again.
  // Reject only exact consecutive repeats; changed feature arguments are
  // evidence of recovery rather than an infinite retry loop.
  assert.ok(failedCaptureCalls.length <= createCalls.length + 1,
    `右侧视图调用次数与几何修正次数不匹配，实际 ${failedCaptureCalls.length} 次`);
  for (let index = 1; index < failedCaptureCalls.length; index += 1) {
    assert.notDeepEqual(failedCaptureCalls[index].arguments, failedCaptureCalls[index - 1].arguments,
      '右侧视图不应连续重复相同参数');
  }
  const outputPath = path.resolve(__dirname, `../../artifacts/ai-cad-feature${compatibility ? '-compat' : ''}`);
  fs.mkdirSync(outputPath, { recursive: true });
  fs.writeFileSync(path.join(outputPath, 'report.json'), JSON.stringify({
    sessionId,
    directory: report.directory,
    workflow: report.workflow,
    calls: report.calls.map(({ name, arguments: args }) => ({ name, arguments: args })),
    captureCalls: failedCaptureCalls.length,
  }, null, 2));
  console.log(JSON.stringify({
    passed: true,
    sessionId,
    directory: report.directory,
    createCadCalls: createCalls.length,
    captureCalls: failedCaptureCalls.length,
  }));
  await browser.close();
  browser = undefined;
})().catch((error) => {
  console.error(error);
  browser?.close().catch(() => {});
  process.exitCode = 1;
});
