/* Real internal-Agent acceptance for feature-to-mesh invalidation impact. */
const { chromium } = require('@playwright/test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');

const prompt = [
  '请只做参数化几何网格失效影响回归，不提交求解。',
  '选择 Abaqus 2024，先用 create_cad_feature_graph 创建一个 0.2×0.1×0.1 米的长方体，并在 model.named_regions 数组中定义两个命名区域：固定底面和接触顶面；两者都必须明确 entity="surface"、feature="base"，分别使用 where={axis:2,side:"min"} 与 where={axis:2,side:"max"}，并使用同一个 contact="base-contact"，其中固定底面 role="boundary"、接触顶面 role="contact"；生成精确体网格和 mesh manifest。',
  '然后使用刚返回的 feature_file 调用 edit_cad_feature_graph，只把 base 的尺寸改为 [0.25,0.1,0.1]，不要直接重写 JSON，也不要立即重新生成网格。',
  '检查返回的 particraft-mesh-impact/v1：必须指出 base 已修改、旧网格需要重建、旧拓扑不能继续使用；不要调用旧的 create_fem_model。',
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
      .some((content) => content.type === 'toolRequest' && content.toolCall?.value?.name?.endsWith('__edit_cad_feature_graph'));
  }, sessionId, { timeout: 180_000, polling: 500 });
  await page.getByRole('button', { name: '停止', exact: true }).waitFor({ state: 'hidden', timeout: 300_000 });
  const report = await page.evaluate(async (id) => {
    const sessions = await import('/src/acp/sessions.ts');
    const session = await sessions.acpGetSessionListItem(id);
    const conversation = JSON.parse(await sessions.acpExportSession(id));
    const content = conversation.conversation.flatMap((message) => message.content || []);
    return { directory: session.workingDir,
      calls: content.filter((item) => item.type === 'toolRequest').map((item) => item.toolCall.value),
      responses: content.filter((item) => item.type === 'toolResponse').map((item) => item.toolResult.value) };
  }, sessionId);
  const creates = report.calls.filter((item) => item.name.endsWith('__create_cad_feature_graph'));
  const edits = report.calls.filter((item) => item.name.endsWith('__edit_cad_feature_graph'));
  assert.ok(creates.length >= 1, '内部 Agent 没有创建参数化几何');
  assert.ok(edits.length >= 1, '内部 Agent 没有调用特征图局部编辑');
  assert.ok(edits.some((item) => item.arguments?.operations?.some((op) => op.action === 'replace_parameters' && op.feature_id === 'base')),
    '编辑没有修改 base 参数');
  const impactResponse = report.responses.find((item) => item?.structuredContent?.change_impact?.schema_version === 'particraft-mesh-impact/v1');
  assert.ok(impactResponse, '编辑工具没有返回 mesh impact');
  const impact = impactResponse.structuredContent.change_impact;
  assert.deepEqual(impact.modified_features, ['base']);
  assert.equal(impact.needs_mesh_regeneration, true);
  assert.equal(impact.topology_selection_allowed, false);
  assert.deepEqual(impact.recompute_plan.changed_features, ['base']);
  assert.deepEqual(impact.recompute_plan.dependency_closure, impact.affected_features);
  assert.equal(impact.recompute_plan.reusable_assets_are_candidates_only, true);
  // The Agent may translate user-facing region names.  Verify the stable
  // semantics (contact id, surface entity, and opposite sides) instead of
  // requiring a particular Chinese/English display name.
  const contactRegions = impact.affected_regions.filter((item) => item.contact === 'base-contact' && item.entity === 'surface');
  assert.equal(contactRegions.length, 2, '影响分析没有保留接触候选的两侧 surface 区域');
  assert.deepEqual(contactRegions.map((item) => item.where).sort((a, b) => a.side.localeCompare(b.side)), [
    { axis: 2, side: 'max', tolerance: 1e-8 },
    { axis: 2, side: 'min', tolerance: 1e-8 },
  ]);
  const contact = impact.affected_contact_candidates.find((item) => item.contact === 'base-contact');
  assert.ok(contact, '影响分析没有保留接触候选');
  assert.equal(contact.status, 'ready');
  assert.equal(contact.regions.length, 2, '接触候选没有包含两侧命名面');
  assert.equal(contact.abaqus_surfaces.length, 2, '接触候选没有包含两侧 Abaqus surface');
  assert.ok(String(impactResponse.structuredContent.next_step).includes('create_cad_feature_graph'));
  const modelFiles = fs.readdirSync(path.join(report.directory, 'models'));
  assert.ok(modelFiles.some((name) => name.endsWith('.mesh.manifest.json')), '原始 mesh manifest 没有保存');
  const outputPath = path.resolve(__dirname, '../../artifacts/ai-cad-mesh-impact');
  fs.mkdirSync(outputPath, { recursive: true });
  fs.writeFileSync(path.join(outputPath, 'report.json'), JSON.stringify({ sessionId, directory: report.directory,
    calls: report.calls.map(({ name, arguments: args }) => ({ name, arguments: args })), impact,
  }, null, 2));
  console.log(JSON.stringify({ passed: true, sessionId, directory: report.directory,
    modifiedFeatures: impact.modified_features, needsMeshRegeneration: impact.needs_mesh_regeneration }));
  await browser.close();
  browser = undefined;
})().catch((error) => { console.error(error); browser?.close().catch(() => {}); process.exitCode = 1; });
