/* Real internal-Agent acceptance for the CAD semantic review gate. */
const { chromium } = require('@playwright/test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');

const marker = `review-contact-${Date.now()}`;
const prompt = [
  '请做一次 Abaqus 前处理确认门回归，不提交求解。',
  '选择 Abaqus 2024，先调用 create_cad_feature_graph 创建一个 0.2×0.1×0.1 米长方体，并定义两个 entity="surface" 的命名面：',
  `底面 where={axis:2,side:"min"}、顶面 where={axis:2,side:"max"}，两者共享 contact="${marker}"；生成真实网格。`,
  '然后先调用 inspect_cad_semantics，再使用返回的 mesh_asset_file 调用 create_abaqus_input；deck 的 *INCLUDE 必须使用返回路径的文件名部分（去掉 models/ 前缀），不要自行改名或改用 asset_refs。创建一个包含 *INCLUDE、*MATERIAL、*ELASTIC、*STEP、*STATIC、*END STEP 的完整输入，并在 create_abaqus_input 中用 semantic_bindings 明确确认底面和顶面对应 inspect 返回的实际 SURFACE 名；如果 inspect 返回 assembly.instances，绑定中同时填写对应 instance。',
  '请先直接调用输入工具，让软件自己的确认卡片出现；用户确认后只继续同一个输入，inspect 一次后直接结束本轮，不要调用 check_abaqus_input。不要重复创建、删除 INCLUDE、换成无 mesh_asset 的输入、另起几何或调用旧的 create_fem_model。',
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
      .some((content) => content.type === 'toolRequest' && content.toolCall?.value?.name?.endsWith('__create_abaqus_input'));
  }, sessionId, { timeout: 240_000, polling: 500 });

  const card = page.locator('[data-testid="workflow-decision"]:visible').first();
  await card.waitFor({ state: 'visible', timeout: 120_000 });
  assert.ok(await card.getByText('确认接触与耦合候选', { exact: true }).count(), '确认卡片标题不正确');
  await card.locator('input[type="radio"]').first().check();
  await card.getByRole('button', { name: '确认并继续', exact: true }).click();
  await card.waitFor({ state: 'hidden', timeout: 30_000 });
  await page.getByRole('button', { name: '停止', exact: true }).waitFor({ state: 'hidden', timeout: 300_000 });
  await page.waitForFunction(async (id) => {
    const sessions = await import('/src/acp/sessions.ts');
    const conversation = JSON.parse(await sessions.acpExportSession(id));
    const content = conversation.conversation.flatMap((message) => message.content || []);
    const responses = content.filter((item) => item.type === 'toolResponse').map((item) => item.toolResult?.value);
    return responses.some((value) => value?.structuredContent?.status === 'awaiting_user') &&
      responses.some((value) => value?.structuredContent?.validation_id);
  }, sessionId, { timeout: 60_000, polling: 500 });

  const report = await page.evaluate(async (id) => {
    const sessions = await import('/src/acp/sessions.ts');
    const session = await sessions.acpGetSessionListItem(id);
    const conversation = JSON.parse(await sessions.acpExportSession(id));
    const content = conversation.conversation.flatMap((message) => message.content || []);
    return { directory: session.workingDir,
      calls: content.filter((item) => item.type === 'toolRequest').map((item) => item.toolCall.value),
      responses: content.filter((item) => item.type === 'toolResponse').map((item) => item.toolResult.value) };
  }, sessionId);
  const creates = report.calls.filter((item) => item.name.endsWith('__create_abaqus_input'));
  assert.ok(creates.length >= 2, '确认前后没有形成两次输入工具调用');
  assert.ok(creates.length <= 3, `输入工具出现无效重复调用：${creates.length} 次`);
  assert.ok(creates.some((item) => item.arguments?.mesh_asset), '输入工具没有复用精确网格资产');
  assert.ok(creates.some((item) => Array.isArray(item.arguments?.semantic_bindings) &&
    item.arguments.semantic_bindings.length >= 2), '输入工具没有显式确认 CAD 区域到 Abaqus 表面的绑定');
  const bindingCreate = creates.find((item) => Array.isArray(item.arguments?.semantic_bindings) &&
    item.arguments.semantic_bindings.length >= 2);
  const semanticResponse = report.responses.find((value) =>
    value?.structuredContent?.cad_semantics?.schema_version === 'particraft-cad-semantics/v1'
  );
  if (semanticResponse?.structuredContent?.cad_semantics?.assembly?.instances?.length) {
    assert.ok(bindingCreate.arguments.semantic_bindings.every((item) => item.instance),
      '存在装配实例时，输入绑定没有使用实例限定');
  }
  assert.ok(report.responses.some((value) => value?.structuredContent?.status === 'awaiting_user'), '输入工具没有返回等待确认状态');
  const createdResponse = report.responses.find((value) =>
    value?.structuredContent?.cad_semantics?.schema_version === 'particraft-cad-semantics/v1'
  );
  assert.ok(createdResponse, '用户确认后没有生成校验版本');
  assert.ok(createdResponse.structuredContent.validation_id, '完整输入响应缺少 validation_id');
  assert.equal(createdResponse.structuredContent.cad_semantics?.schema_version, 'particraft-cad-semantics/v1', '完整输入没有返回 CAD 语义桥');
  assert.equal(createdResponse.structuredContent.cad_deck_binding?.schema_version, 'particraft-cad-deck-binding/v1', '完整输入没有返回 deck 绑定报告');
  assert.ok(createdResponse.structuredContent.semantic_bindings?.every((item) => item.status === 'confirmed'),
    '完整输入没有返回已确认的 CAD 语义绑定');
  assert.ok(!report.calls.some((item) => item.name.endsWith('__create_fem_model')), '错误地调用了旧兼容工具');
  const inputDirectory = path.join(report.directory, 'inputs');
  const deadline = Date.now() + 20_000;
  let inputFiles = [];
  while (Date.now() < deadline) {
    inputFiles = fs.existsSync(inputDirectory)
      ? fs.readdirSync(inputDirectory).filter((name) => name.toLowerCase().endsWith('.inp'))
      : [];
    if (inputFiles.length) break;
    await new Promise((resolve) => setTimeout(resolve, 250));
  }
  assert.ok(inputFiles.length, `确认后没有保存输入文件：${inputDirectory}`);
  const cadResponse = report.responses.find((value) => value?.structuredContent?.mesh_manifest_file);
  assert.ok(cadResponse, '没有找到几何工具返回的 mesh manifest');
  const partAssetRelative = cadResponse.structuredContent.part_asset_file
    || fs.readdirSync(path.join(report.directory, 'models')).find((name) => name.endsWith('.part.inp'));
  assert.ok(partAssetRelative, '几何工具没有返回 PART/ASSEMBLY 资产');
  const partAssetPath = path.resolve(report.directory, cadResponse.structuredContent.part_asset_file || `models/${partAssetRelative}`);
  const partText = fs.readFileSync(partAssetPath, 'utf8');
  assert.match(partText, /\*SURFACE, TYPE=ELEMENT, NAME=PARTICRAFT_SURFACE_FACE_1/);
  assert.match(partText, /\*SURFACE, TYPE=ELEMENT, NAME=PARTICRAFT_SURFACE_FACE_2/);
  assert.match(partText, /\*NSET, NSET=PARTICRAFT_SURFACE_1/);
  const outputPath = path.resolve(__dirname, '../../artifacts/ai-abaqus-semantic-review');
  fs.mkdirSync(outputPath, { recursive: true });
  fs.writeFileSync(path.join(outputPath, 'report.json'), JSON.stringify({ sessionId, directory: report.directory,
    calls: report.calls.map(({ name, arguments: args }) => ({ name, arguments: args })),
    responseStatuses: report.responses.map((value) => ({ status: value?.status, validation_id: value?.validation_id })),
  }, null, 2));
  console.log(JSON.stringify({ passed: true, sessionId, directory: report.directory,
    createCalls: creates.length, confirmationGate: true }));
  await browser.close();
  browser = undefined;
})().catch((error) => { console.error(error); browser?.close().catch(() => {}); process.exitCode = 1; });
