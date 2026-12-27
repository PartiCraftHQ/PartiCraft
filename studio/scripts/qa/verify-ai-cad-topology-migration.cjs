/* Real internal-Agent acceptance for revision-local topology migration. */
const { chromium } = require('@playwright/test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');

const prompt = [
  '请只做 CAD 拓扑引用迁移回归，不提交求解，不调用 MPM/YAML 脚本工具。',
  '选择 Abaqus 2024，调用 create_cad_feature_graph 创建单位为 m、标题“拓扑迁移回归”的单实体盒 base，size=[0.1,0.1,0.1]，result=base，并定义 named_regions=[{name:"top",feature:"base",entity:"surface",where:{axis:2,side:"max"}}]，mesh_size=0.2。',
  '拿到 feature_file 后立即调用一次 load_cad_feature_graph，确认复载结果中的 model、feature_revision、named_regions 和 mesh_info；读取 mesh_info.geometry_metrics 中实际 B-Rep 的 bbox_dimensions 与 solid_volume 做一次尺寸核对；不要从网格节点反推，也不要猜测文件内容或重新创建来代替复载。',
  '保持标题、mesh_size 和 top 区域意图不变，第二次直接调用 create_cad_feature_graph 重建同一几何，但把 feature id 和 result 从 base 改名为 renamed_base，同时把 named_regions.top.feature 改为 renamed_base，size 仍为 [0.1,0.1,0.1]。第二次创建应返回 particraft-topology-migration/v1；读取其中旧 feature id 的重命名候选、topology_key 和 current_feature_revision。',
  '随后调用 select_cad_topology，使用第二次创建返回的 mesh_data_file、该候选 topology_key 和 expected_revision=current_feature_revision，确认返回 status=matched。不要使用旧 topology_key 或旧 OCC tag。',
  '然后用第二次返回的 mesh_asset_file 尝试调用一次 create_abaqus_input，但故意不传 semantic_bindings，确认服务拒绝未重新确认的拓扑；再调用 inspect_cad_semantics 读取当前 top 区域的实际 Abaqus 表面名，用该名称传 semantic_bindings 重试同一个完整 deck（包含 *INCLUDE、*MATERIAL、*ELASTIC、*STEP、*STATIC、*END STEP）。',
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
    const content = conversation.conversation.flatMap((message) => message.content || []);
    return content.filter((item) => item.type === 'toolRequest' && item.toolCall?.value?.name?.endsWith('__create_cad_feature_graph')).length >= 2
      || /额度不足|Credits exhausted|Insufficient Balance/i.test(document.body.innerText);
  }, sessionId, { timeout: 240_000, polling: 500 });
  await page.getByRole('button', { name: '停止', exact: true }).waitFor({ state: 'hidden', timeout: 300_000 });
  // The UI stop state can flip before the session persistence layer has
  // appended the final tool responses. Wait for the actual persisted calls,
  // rather than racing the renderer.
  await page.waitForFunction(async (id) => {
    const sessions = await import('/src/acp/sessions.ts');
    const conversation = JSON.parse(await sessions.acpExportSession(id));
    const calls = conversation.conversation.flatMap((message) => message.content || [])
      .filter((item) => item.type === 'toolRequest').map((item) => item.toolCall?.value?.name || '');
    return /额度不足|Credits exhausted|Insufficient Balance/i.test(document.body.innerText)
      || (calls.filter((name) => name.endsWith('__create_cad_feature_graph')).length >= 2
      && calls.some((name) => name.endsWith('__load_cad_feature_graph'))
      && calls.some((name) => name.endsWith('__select_cad_topology')));
  }, sessionId, { timeout: 30_000, polling: 250 });
  const report = await page.evaluate(async (id) => {
    const sessions = await import('/src/acp/sessions.ts');
    const session = await sessions.acpGetSessionListItem(id);
    const conversation = JSON.parse(await sessions.acpExportSession(id));
    const content = conversation.conversation.flatMap((message) => message.content || []);
    return { directory: session.workingDir,
      calls: content.filter((item) => item.type === 'toolRequest').map((item) => item.toolCall.value),
      responses: content.filter((item) => item.type === 'toolResponse').map((item) => item.toolResult.value) };
  }, sessionId);
  const visibleText = await page.locator('body').innerText();
  if (/额度不足|Credits exhausted|Insufficient Balance/i.test(visibleText)) {
    throw new Error('内部 Agent 验收被供应商额度阻塞：界面显示“额度不足 / Credits exhausted: Insufficient Balance”；补充额度或切换可用模型后再运行。');
  }
  const creates = report.calls.filter((item) => item.name.endsWith('__create_cad_feature_graph'));
  assert.equal(creates.length, 2, '内部 Agent 没有恰好创建两次特征图');
  const loads = report.calls.filter((item) => item.name.endsWith('__load_cad_feature_graph'));
  assert.ok(loads.length >= 1, '内部 Agent 没有使用已暴露的特征图复载工具');
  const loaded = report.responses.find((item) => item?.structuredContent?.feature_file
    && item?.structuredContent?.model?.result === 'base'
    && item?.structuredContent?.mesh_info?.geometry_metrics?.bbox_dimensions
    && item?.structuredContent?.mesh_info?.geometry_metrics?.solid_volume > 0);
  assert.ok(loaded, '特征图复载没有返回当前模型和 mesh_info');
  const secondResponse = report.responses.find((item) => item?.structuredContent?.topology_migration?.schema_version === 'particraft-topology-migration/v1');
  assert.ok(secondResponse, '第二次创建没有返回拓扑迁移报告');
  const migration = secondResponse.structuredContent.topology_migration;
  assert.ok(migration.candidate_count > 0, '拓扑迁移报告没有候选');
  assert.ok(migration.returned_candidate_count <= 32, '拓扑迁移响应没有限制实体候选数量');
  assert.equal(typeof migration.candidates_truncated, 'boolean');
  assert.equal(migration.requires_agent_or_user_confirmation, true);
  const firstCandidate = migration.candidates.find((item) => item.candidates?.length && item.status !== 'missing');
  assert.ok(firstCandidate, '没有可供重新选择的拓扑候选');
  const renameCandidate = migration.candidates.find((item) => item.feature_id === 'base'
    && item.current_feature_id === 'renamed_base'
    && item.candidates?.some((candidate) => candidate.reasons?.includes('feature_id_changed')));
  assert.ok(renameCandidate, '没有返回 feature id 重命名候选');
  const allCandidates = migration.candidates.flatMap((item) => item.candidates || []);
  assert.ok(allCandidates.length > 0, '迁移报告没有展开候选实体');
  for (const candidate of allCandidates.slice(0, 12)) {
    assert.ok(Object.hasOwn(candidate, 'adjacency_status'), '迁移候选没有相邻语义状态');
    assert.ok(Array.isArray(candidate.adjacency_signature), '迁移候选没有相邻语义签名');
    assert.ok(['unchanged', 'overlap', 'changed', 'unavailable'].includes(candidate.adjacency_status),
      '迁移候选的相邻语义状态无效');
  }
  const select = report.calls.find((item) => item.name.endsWith('__select_cad_topology')
    && allCandidates.some((candidate) => candidate.topology_key === item.arguments?.topology_key));
  assert.ok(select, '内部 Agent 没有使用迁移报告中的当前 topology_key 重新选择');
  assert.equal(select.arguments.expected_revision, migration.current_feature_revision);
  const selected = report.responses.find((item) => item?.structuredContent?.status === 'matched' && item?.structuredContent?.feature_revision === migration.current_feature_revision);
  assert.ok(selected, '迁移后的拓扑选择没有返回当前修订 matched');
  const createsInput = report.calls.filter((item) => item.name.endsWith('__create_abaqus_input'));
  assert.ok(createsInput.length >= 2, '拓扑迁移后没有测试 Abaqus 输入确认门');
  assert.ok(createsInput.some((item) => !item.arguments?.semantic_bindings), '没有先验证缺少 semantic_bindings 的拒绝路径');
  assert.ok(createsInput.some((item) => Array.isArray(item.arguments?.semantic_bindings) &&
    item.arguments.semantic_bindings.length > 0), '没有使用当前拓扑重新确认语义绑定');
  assert.ok(report.responses.some((item) => String(item?.structuredContent?.summary || '').includes('必须先重新确认当前命名区域')),
    '缺少拓扑重新确认的可操作拒绝诊断');
  const confirmedInput = report.responses.find((item) => item?.structuredContent?.semantic_bindings?.every((binding) => binding.status === 'confirmed'));
  assert.ok(confirmedInput, '拓扑重新确认后没有生成已确认的 Abaqus 输入');
  assert.ok(!report.calls.some((item) => item.name.endsWith('__run_project_script') || item.name.endsWith('__create_fem_model')), '内部 Agent 错误调用了脚本或旧兼容工具');
  const outputPath = path.resolve(__dirname, '../../artifacts/ai-cad-topology-migration');
  fs.mkdirSync(outputPath, { recursive: true });
  fs.writeFileSync(path.join(outputPath, 'report.json'), JSON.stringify({ sessionId, directory: report.directory,
    migration, selected: selected.structuredContent }, null, 2));
  console.log(JSON.stringify({ passed: true, sessionId, directory: report.directory,
    candidateCount: migration.candidate_count, status: selected.structuredContent.status }));
  await browser.close();
  browser = undefined;
})().catch((error) => { console.error(error); browser?.close().catch(() => {}); process.exitCode = 1; });
