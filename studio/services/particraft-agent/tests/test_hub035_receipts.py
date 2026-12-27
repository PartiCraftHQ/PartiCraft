"""Long tool receipts must survive the actual JSON boundary to the model."""
import asyncio
import json
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from particraft_agent.agent import Agent
from particraft_agent.model_protocol import ModelTurn
from test_hub024_turn_status import Tool, status


def test_cad_summary_survives_folded_and_acp_budgets_without_echoing_details():
    from particraft_agent.state_ledger import project_model_view
    from particraft_agent.tool_receipt import bounded_tool_json

    diag = dict(sampling_basis='assigned_before_rigid_exclusion',
                boundary_only_solid_count=3, no_strict_interior_solid_count=5, unsampled_solid_count=2, no_candidate_solid_count=1, section_group_count=1,
                section_level_count=2, section_issue='zero_signed_area_or_orientation_reversal',
                sections=[dict(solid_index=1, axis=0, levels_mm=[1, 2])])
    data = dict(ok=True, validation_id='v', cad_diagnostics=diag, input_preview=dict(cad_diagnostics=diag),
                frozen_input=dict(cad_diagnostics=diag), prepared_parts=[dict(part_id='x' * 200)] * 300,
                warnings=[dict(message='w' * 5000)] * 20)
    raw = dict(structuredContent=data)
    active = project_model_view(raw, tool_name='compose_solver_case')
    assert json.dumps(active).count('"cad_diagnostics"') == 1
    folded = project_model_view(raw, tool_name='compose_solver_case', folded=True)
    bounded = json.loads(bounded_tool_json(active, json.dumps(active), 950))
    acp = Agent._bound_raw_output(dict(schema_version=1, ui_view=raw, refs=[dict(handle='ref')]))
    assert acp['refs'] == [dict(handle='ref')]
    for result in (folded, bounded, acp['ui_view']):
        summary = result['structuredContent']['cad_diagnostics']
        for key in set(diag) - {'sections'}:
            assert summary[key] == diag[key]
    assert data['frozen_input']['cad_diagnostics'] == diag


def test_composed_receipt_keeps_mcp_identity_assets_and_diagnostics():
    assets = [dict(role=role, artifact_id=str(i) * 32, sha256='a' * 64)
              for i, role in enumerate(('rigid_surface', 'soil_particles', 'water_particles'))]
    parts = [dict(role_tag=a['role'], particle_count=count, excluded_rigid_particles=0)
             for a, count in zip(assets, [0, 6912, 7488])]
    data = dict(frozen_input=dict(padding='x' * 11000), ok=True, status='valid', validation_id='v' * 32,
                assets=assets, prepared_parts=parts, issues=[], warnings=[dict(code='CHECK', message='Review')],
                discretization_diagnostics=dict(grid_kind='uniform', max_level=None,
                                                distributions=[dict(particle_count=6912)]),
                parameters=dict(padding='z' * 9300, api_key='secret-value'))
    outcome = dict(structuredContent=data, content=[dict(type='text', text=json.dumps(data))])
    raw = Agent._compact_tool_payload(outcome)
    assert len(raw) <= 16000 and 'secret-value' not in raw
    receipt = json.loads(raw)
    assert receipt['truncated'] and receipt['originalChars'] > 20000
    public = receipt['structuredContent']
    for key in ('ok', 'validation_id', 'status', 'assets', 'prepared_parts', 'issues', 'warnings',
                'discretization_diagnostics'):
        assert public[key] == data[key]
    assert len(data['parameters']['padding']) == 9300


@pytest.mark.parametrize('limit', [128, 600, 2048, 16000])
def test_rejection_escaped_json_budget_and_no_stale_ids(limit):
    noisy = '"\\\n\x01' * 8000
    payload = dict(isError=True, structuredContent=dict(
        ok=False, status='invalid', code='BAD_GRID',
        warnings=[dict(code='LONG', message=noisy)] * 10,
        issues=[dict(code='AXIS', pointer='/grid', message='Bearer abcdef123456 ' + noisy)],
        frozen_input=dict(validation_id='stale'), traceback='private', api_key='secret-value'))
    raw = Agent._compact_tool_payload(payload, limit)
    assert len(raw) <= limit
    receipt = json.loads(raw)
    assert receipt['isError'] and receipt['structuredContent']['ok'] is False
    assert all(x not in raw for x in ['abcdef123456', 'private', 'stale', 'secret-value'])
    if limit >= 2048:
        data = receipt['structuredContent']
        assert data['issues'][0]['code'] == 'AXIS' and data['issues'][0]['pointer'] == '/grid'
        assert data['status'] == 'invalid' and data['code'] == 'BAD_GRID'


def test_plain_outcome_generic_preview_and_older_context_stay_bounded():
    huge = '"\\\n' * 30000
    raw = Agent._compact_tool_payload(dict(outcome='not_dispatched', message='access_token=private ' + huge))
    assert len(raw) <= 16000 and 'private' not in raw
    assert json.loads(raw)['outcome'] == 'not_dispatched'
    generic = Agent._compact_tool_payload(dict(structuredContent=dict(big=huge)))
    assert len(generic) <= 16000 and 'structuredContent' in json.loads(generic)['preview']
    short = dict(ok=True, validation_id='v')
    assert json.loads(Agent._compact_tool_payload(short)) == short
    payload = dict(structuredContent=dict(**short, issues=[dict(code='X', message='Y' * 3000)]))
    message = dict(role='tool', content=Agent._compact_tool_payload(payload))
    from particraft_agent.agent import Session
    session = Session("compact", messages=[message])
    original = message["content"]
    Agent._compact_session(None, session)
    assert message['content'] == original and session.metadata['compactThrough'] == 1
    assert json.loads(message['content'])['structuredContent']['validation_id'] == 'v'


@pytest.mark.parametrize('state', [dict(outcome='unknown'), dict(submissionState='unknown')])
def test_oversized_unknown_submission_replays_without_dispatch(tmp_path, state):
    async def exercise():
        tool = Tool([dict(**state, message='lost' * 9000, idempotency_key='original')])
        tool.name = 'submit_solver_job'
        turns = [ModelTurn('', [dict(id=str(i), function=dict(name=tool.name, arguments=json.dumps(
            dict(idempotency_key=key))))], 'tool_calls') for i, key in enumerate(('original', 'fresh'))]
        model = SimpleNamespace(reports_turn_status=True, replay_scope=('mock',),
                                complete=AsyncMock(side_effect=[*turns, ModelTurn('verify', [], 'stop')]))
        agent = Agent(model, lambda _: None)
        session = await agent._new_session(dict(cwd=str(tmp_path), mcpServers=[]))
        session.tools[tool.name] = tool
        await agent._prompt(session, [dict(type='text', text='run')])
        assert tool.calls == 1 and status(session.history)[0]['submissionState'] == 'unknown'
        replies = [m['content'] for m in session.messages if m['role'] == 'tool']
        assert len(replies) == 2 and replies[0] == replies[1]
        public = json.loads(replies[0])['structuredContent']
        assert public['idempotency_key'] == 'original' and state.items() <= public.items()
        assert 'job_id' not in public
        await agent.shutdown()
    asyncio.run(exercise())


@pytest.mark.parametrize('state', ['preparing', 'running', 'succeeded', 'cancel_requested', 'cancelled',
                                   'interrupted', 'failed'])
def test_poll_preserves_public_job_across_context_compaction(state):
    job_id = 'job-' + 'a' * 32
    done = state in ('succeeded', 'cancelled', 'failed', 'interrupted')
    progress = dict(phase=state, fraction=None if state == 'preparing' else .625,
                    diagnostics=dict(step=41, time_s=.205, end_time_s=.32, saved_frames=21,
                                     native_stage='fluid_prepare', private='do-not-copy'))
    job = dict(job_id=job_id, status=state, progress=progress, resumable=False)
    if state == 'succeeded':
        job['result_revision'] = 'f' * 64
    if state == 'failed':
        job['error'] = dict(code='WORKER_CRASHED', retryable=False, message='worker stopped at F:\\private\\dump',
                            details=dict(returncode=0xC0000005, last_stage='solve', fault_id='pc-1',
                                         public_summary='exit token=do-not-copy', stderr_tail='/tmp/private'))
        job['diagnostic_artifacts'] = [dict(artifact_id='diag', path='/tmp/private')]
    follow = dict(id='follow-1', job_id=job_id, state='waiting', intentRevision=7, directory='F:/private',
                  instructions='do-not-copy', constraints={'password': 'do-not-copy'})
    events = dict(events=[dict(job_id='wrong', message='do-not-copy' * 300, status='succeeded')] * 30)
    result = dict(ok=True, job=job, finished=done, events=events, follow_up=follow,
                  job_link='tianix-job:mpm:' + job_id)
    raw = Agent._compact_tool_payload(dict(structuredContent=result))
    small = Agent._compact_tool_payload(json.loads(raw), 600)
    for text, limit in ((raw, 16000), (small, 600)):
        assert len(text) <= limit and not any(s in text for s in ('wrong', 'private', 'do-not-copy'))
        payload = json.loads(text)['structuredContent']
        item = payload['job']
        assert payload['ok'] and payload['finished'] is done
        assert item['job_id'] == job_id and item['status'] == state
        assert item['progress']['fraction'] == progress['fraction']
        assert item['progress']['diagnostics']['step'] == 41
        assert payload['follow_up']['state'] == 'waiting' and payload['follow_up']['id'] == 'follow-1'
        if state == 'succeeded':
            assert item['result_revision'] == 'f' * 64
        if state == 'failed':
            assert item['error']['code'] == 'WORKER_CRASHED'
            assert item['error']['details']['returncode'] == 0xC0000005
    full = json.loads(raw)['structuredContent']
    assert full['job_link'] == result['job_link'] and full['follow_up']['intentRevision'] == 7
    assert full['job']['progress']['diagnostics']['saved_frames'] == 21
    if state == 'failed':
        assert full['job']['diagnostic_artifacts'][0]['artifact_id'] == 'diag'
        assert full['job']['error']['details']['last_stage'] == 'solve'


@pytest.mark.parametrize("folded", [False, True])
@pytest.mark.parametrize("job_status", ["queued", "running", "unknown"])
def test_submission_snapshot_survives_model_projection_only(folded, job_status):
    from particraft_agent.state_ledger import project_model_view

    data = dict(ok=True, job_id="j1", status=job_status, monitoring="desktop_background", validation_id="v" * 90,
                job=dict(job_id="j1", status=job_status), job_link="tianix-job:mpm:j1", summary="x" * 4000)
    raw = dict(structuredContent=data)
    view = project_model_view(raw, tool_name="submit_solver_job", folded=folded)
    receipt = json.loads(Agent._compact_tool_payload(view, 300))["structuredContent"]
    note = view["structuredContent"]["status_note"]
    assert "本次回执记录的状态" in note and "提交时" not in note and "未经后续核实" in note
    assert receipt["status_note"] == note
    assert receipt["job"] == data["job"] and receipt["job_link"] == data["job_link"]
    assert "status_note" not in data
    assert "status_note" not in project_model_view(data, tool_name="get_solver_job")


@pytest.mark.parametrize("folded", [False, True])
@pytest.mark.parametrize("rich", [False, True])
@pytest.mark.parametrize("state", ["running", "failed"])
def test_busy_submission_receipt_priority(folded, rich, state):
    from particraft_agent.state_ledger import project_model_view

    job_id = "job-" + "b" * 32
    link = "tianix-job:mpm:" + job_id
    job = dict(job_id=job_id, status=state, progress=dict(fraction=0.25, phase="solving", step=123,
               diagnostics=dict(step=123, time_s=0.1, end_time_s=0.4, saved_frames=10)))
    if rich:
        job.update(result_revision="a" * 64, cancel_requested=False)
    data = dict(ok=True, job_id=job_id, status=state, job=job, summary="x" * 4000)
    if state == "failed":
        job["error"] = dict(code="FAILED", details=dict(returncode=-9)) if rich else "example"
    else:
        data["monitoring"] = "desktop_background"
    for supplied in (link, "tianix-job:mpm:wrong", None):
        raw = dict(structuredContent=dict(data, job_link=supplied))
        view = project_model_view(raw, tool_name="submit_solver_job", folded=folded)
        for budget in (256, 300, 400, 600, 8000):
            encoded = Agent._compact_tool_payload(view, budget)
            assert len(encoded) <= budget
            receipt = json.loads(encoded)["structuredContent"]
            assert receipt["job"]["job_id"] == job_id and receipt["job"]["status"] == state
            assert receipt.get("job_link") == (link if supplied == link else None)
            if state == "failed":
                assert receipt["job"]["error"] == job["error"] and "status_note" not in receipt
            else:
                assert receipt["status_note"] == view["structuredContent"]["status_note"]


def test_poll_small_budget_keeps_unknown_and_never_promotes_preview_or_events():
    data = dict(ok=False, job=dict(status='unknown'), idempotency_key='original', events={'job_id': 'wrong'},
                preview='{"job_id":"wrong"}' * 4000)
    raw = Agent._compact_tool_payload(dict(isError=True, submissionState='unknown', structuredContent=data), 256)
    receipt = json.loads(raw)
    assert len(raw) <= 256 and receipt['isError'] and receipt['submissionState'] == 'unknown'
    assert receipt['structuredContent']['idempotency_key'] == 'original'
    assert receipt['structuredContent']['job'] == {'status': 'unknown'} and 'wrong' not in raw
    plain = dict(job=dict(job_id='job-1', status='failed', error=dict(code='FAILED', details=dict(returncode=-9))),
                 ok=True, finished=True, events=['noise' * 3000])
    small = Agent._compact_tool_payload(plain, 200)
    assert len(small) <= 200 and json.loads(small)['job'] == plain['job']
    assert 'wrong' not in Agent._compact_tool_payload(dict(structuredContent=dict(
        data, job=dict(job_id='job-2', status='running'), job_link='tianix-job:mpm:wrong',
        follow_up=dict(job_id='wrong', state='waiting'))), 600)


def test_historical_poll_preserves_readonly_result_binding_and_scrubs_paths():
    source = dict(read_only=True, job_id='job-1', manifest_revision='a' * 64, workspace_id='ws')
    data = dict(ok=True, finished=True, result_source=dict(source, path='F:/private/manifest'),
                summary='{"access_token":"private"}', job=dict(job_id='job-1', status='succeeded'),
                events=dict(next_seq=114, has_more=False, events=['private'] * 9000))
    raw = Agent._compact_tool_payload(dict(structuredContent=data))
    assert 'private' not in raw
    result = json.loads(raw)['structuredContent']
    assert result['result_source'] == source
    assert result['events'] == dict(next_seq=114, has_more=False)
    assert 'follow_up' not in result
    data['job'] = dict(job_id='x' * 490, status='unknown')
    tiny = Agent._compact_tool_payload(dict(structuredContent=data, outcome='unknown'), 128)
    assert len(tiny) <= 128 and json.loads(tiny)['outcome'] == 'unknown'
    assert json.loads(tiny)['structuredContent']['job'] == dict(status='unknown')


@pytest.mark.parametrize("folded", [False, True])
def test_failed_snapshot_with_limited_error_budget(folded):
    from particraft_agent.state_ledger import project_model_view

    job_id = "b" * 32
    link = "tianix-job:mpm:" + job_id
    job = dict(job_id=job_id, status="failed", error=dict(message="x" * 65, details=dict(returncode=-9)))
    data = dict(ok=True, job_id=job_id, monitoring="desktop_background", job=job, job_link=link)
    view = project_model_view(dict(structuredContent=data), tool_name="submit_solver_job", folded=folded)
    encoded = Agent._compact_tool_payload(view, 300)
    assert len(encoded) <= 300
    receipt = json.loads(encoded)["structuredContent"]
    assert receipt["job"]["status"] == "failed" and receipt["job_link"] == link
    assert "回执" in receipt["status_note"]
    assert receipt["job"]["error"]["details"]["returncode"] == -9
    summary = receipt["job"]["error"]["message"]
    assert summary.startswith("x") and summary.endswith("…")
