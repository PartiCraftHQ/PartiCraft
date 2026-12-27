"""Regression tests for HUB-004: GIF frame timing sync, solver-mcp loopback bypass, and engineering guardrails."""
from __future__ import annotations

from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
from pathlib import Path
import sys
import threading

import numpy as np
from PIL import Image
import pytest

import particraft_plot as pp
from tianix_solver_mcp import environment_tools, integration_tools, native_results, project_python
from tianix_solver_mcp.studio_adapter import StudioAdapter


@pytest.mark.parametrize(
    ('speed', 'expected_ms'),
    [(1.0, 180), (2.0, 90), (0.5, 360)],
)
def test_row11_gif_uniform_schedule_matches_result_playback_speed(speed: float, expected_ms: int):
    schedule = native_results.compute_gif_frame_schedule(8, speed=speed)
    assert schedule['source_frame_count'] == 8
    assert schedule['encoded_frame_count'] == 8
    assert schedule['durations_ms'] == [expected_ms] * 8
    assert schedule['transition_span_ms'] == 7 * expected_ms


def test_row11_s2_gif_timing_v1_cross_stack_vectors_and_physical_time_unit():
    """S2-GIF-TIMING-V1 mandatory cross-stack parity vectors A, B, C, D + half-up .5 rounding."""
    # Half-up 10ms rounding parity with JS Math.round(ms / 10) * 10 (Python round(2.5) == 2, floor(2.5 + 0.5) == 3)
    assert native_results._round_10ms(25.0) == 30
    assert pp._round_10ms(25.0) == 30
    assert native_results._round_10ms(15.0) == 20
    assert pp._round_10ms(15.0) == 20

    # Vector A: N=21, t=[0.000, 0.005, ..., 0.100], speed=1.0, full frames -> [180] * 21
    vec_a_times = [round(i * 0.005, 6) for i in range(21)]
    sched_a = native_results.compute_gif_frame_schedule(vec_a_times, speed=1.0)
    idx_a, pp_a = pp.gif_frame_durations_ms(vec_a_times, speed=1.0)
    assert sched_a['contract'] == 'S2-GIF-TIMING-V1'
    assert sched_a['durations_ms'] == [180] * 21
    assert idx_a == list(range(21)) and pp_a == [180] * 21

    # Vector B: N=5, t=[0.0, 0.1, 0.2, 0.6, 1.0], speed=1.0, full frames -> [70, 70, 290, 290, 180]
    vec_b_times = [0.0, 0.1, 0.2, 0.6, 1.0]
    sched_b = native_results.compute_gif_frame_schedule(vec_b_times, speed=1.0)
    idx_b, pp_b = pp.gif_frame_durations_ms(vec_b_times, speed=1.0)
    assert sched_b['durations_ms'] == [70, 70, 290, 290, 180]
    assert idx_b == [0, 1, 2, 3, 4] and pp_b == [70, 70, 290, 290, 180]

    # Vector C: N=5, t=[0.0, 0.1, 0.2, 0.6, 1.0], speed=2.0, sample_indices=[0, 2, 4] -> [70, 290, 90]
    sched_c = native_results.compute_gif_frame_schedule(
        vec_b_times, speed=2.0, sample_indices=[0, 2, 4]
    )
    idx_c, pp_c = pp.gif_frame_durations_ms(
        vec_b_times, speed=2.0, sample_indices=[0, 2, 4]
    )
    sched_c_max = native_results.compute_gif_frame_schedule(vec_b_times, speed=2.0, max_frames=3)
    assert sched_c['selected_indices'] == [0, 2, 4]
    assert sched_c['durations_ms'] == [70, 290, 90]
    assert sched_c_max['selected_indices'] == [0, 2, 4] and sched_c_max['durations_ms'] == [70, 290, 90]
    assert idx_c == [0, 2, 4] and pp_c == [70, 290, 90]

    # Vector D: timing_mode="physical" with time_unit="ms" scales by 1.0 (NOT 1000.0)
    ms_times = [0.0, 100.0, 250.0, 400.0]
    sched_d_kw = native_results.compute_gif_frame_schedule(
        ms_times, speed=1.0, timing_mode='physical', time_unit='ms'
    )
    assert sched_d_kw['time_unit'] == 'ms'
    assert sched_d_kw['transition_span_ms'] == 400
    assert sched_d_kw['durations_ms'] == [100, 150, 150, 130]

    dataset_meta = {
        'axes': [{'id': 'time', 'kind': 'time', 'unit': 'ms'}],
        'samples': [{'id': f'f{i}', 'coordinates': {'time': t}} for i, t in enumerate(ms_times)],
    }
    sched_d_meta = native_results.compute_gif_frame_schedule(dataset_meta, speed=1.0, timing_mode='physical')
    _, pp_d_meta = pp.gif_frame_durations_ms(dataset_meta, speed=1.0, timing_mode='physical')
    assert sched_d_meta['durations_ms'] == [100, 150, 150, 130]
    assert pp_d_meta == [100, 150, 150, 130]

    # Verify microsecond / minute / hour unit conversions as well
    sched_us = native_results.compute_gif_frame_schedule(
        [0.0, 50000.0, 100000.0], speed=1.0, timing_mode='physical', time_unit='µs'
    )
    assert sched_us['transition_span_ms'] == 100 and sched_us['durations_ms'] == [50, 50, 50]


def test_row11_gif_nonuniform_physical_timestamps_preserve_proportional_cadence_without_drift():
    samples = [
        {'id': f's{idx}', 'coordinates': {'time': t}}
        for idx, t in enumerate([0.0, 0.05, 0.10, 0.50, 1.00])
    ]
    schedule = native_results.compute_gif_frame_schedule(samples, speed=1.0)
    assert schedule['timing_basis'] == 'preview_proportional_physical_time'
    # 5 frames at 1x -> 4 intervals * 180ms = 720ms total transition span
    assert schedule['transition_span_ms'] == 720
    assert sum(schedule['durations_ms'][:-1]) == 720
    # Dense early steps (0.05s) must get much shorter delays than coarse late steps (0.50s)
    assert schedule['durations_ms'][0] < schedule['durations_ms'][2] < schedule['durations_ms'][3]
    assert all(d >= 10 and d % 10 == 0 for d in schedule['durations_ms'])


def test_row11_gif_subsampling_compensates_frame_durations_and_writes_valid_gif(tmp_path: Path):
    # 41 frames at 1x -> 40 * 180ms = 7200ms transition span; subsampled to 9 frames -> 900ms per kept step!
    frames = [
        np.full((24, 32, 3), fill_value=(idx * 5) % 255, dtype=np.uint8)
        for idx in range(41)
    ]
    gif_out = tmp_path / 'reports' / 'subsampled_preview_sync.gif'
    receipt = native_results.save_gif_animation(frames, gif_out, speed=1.0, max_frames=9)
    assert receipt['source_frame_count'] == 41
    assert receipt['encoded_frame_count'] == 9
    assert receipt['selected_indices'][0] == 0 and receipt['selected_indices'][-1] == 40
    assert receipt['transition_span_ms'] == 40 * 180
    assert receipt['durations_ms'][:-1] == [900] * 8

    with Image.open(gif_out) as im:
        assert im.n_frames == 9
        recorded_durations = []
        for f_idx in range(im.n_frames):
            im.seek(f_idx)
            recorded_durations.append(int(im.info.get('duration', 0)))
    assert recorded_durations == receipt['durations_ms']

    # Also verify particraft_plot.save_gif produces identical timing for Matplotlib / numpy frames
    pp_gif = pp.save_gif(
        frames[:6],
        tmp_path / 'reports' / 'pp_sync.gif',
        frame_times=[0.0, 0.2, 0.4, 0.6, 0.8, 1.0],
        speed=2.0,
    )
    with Image.open(pp_gif) as im2:
        assert im2.n_frames == 6
        durs = []
        for f_idx in range(im2.n_frames):
            im2.seek(f_idx)
            durs.append(int(im2.info.get('duration', 0)))
    assert durs == [90] * 6


def test_row03_row04_solver_mcp_bridge_and_project_python_bypass_dead_proxy(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    monkeypatch.setenv('HTTP_PROXY', 'http://127.0.0.1:9')
    monkeypatch.setenv('HTTPS_PROXY', 'http://127.0.0.1:9')
    monkeypatch.setenv('NO_PROXY', 'internal.corp')

    env = project_python._environment(tmp_path, Path(sys.executable))
    assert '127.0.0.1' in env['NO_PROXY']
    assert 'localhost' in env['NO_PROXY']
    assert env['NO_PROXY'] == env['no_proxy']

    received = []

    class BridgeHandler(BaseHTTPRequestHandler):
        def log_message(self, *_args):
            pass

        def do_POST(self):
            raw = self.rfile.read(int(self.headers.get('Content-Length', 0)))
            received.append((self.path, json.loads(raw)))
            body = json.dumps({'ok': True, 'intentRevision': 3}).encode('utf-8')
            self.send_response(200)
            self.send_header('Content-Type', 'application/json')
            self.send_header('Content-Length', str(len(body)))
            self.end_headers()
            self.wfile.write(body)

    bridge = ThreadingHTTPServer(('127.0.0.1', 0), BridgeHandler)
    threading.Thread(target=bridge.serve_forever, daemon=True).start()
    try:
        (tmp_path / 'conversation.json').write_text(json.dumps({'sessionId': 'sess-1'}), encoding='utf-8')
        monkeypatch.setenv('MPM_CONVERSATION_DIR', str(tmp_path))
        monkeypatch.setenv('MPM_STUDIO_BRIDGE_URL', f'http://localhost:{bridge.server_port}')
        monkeypatch.setenv('MPM_STUDIO_BRIDGE_TOKEN', 'bridge-secret')

        adapter = StudioAdapter()
        wf = adapter.workflow('/read')
        assert wf['intentRevision'] == 3

        env_reply = environment_tools._post_bridge('/gpu-status', {'probe': True})
        assert env_reply['ok'] is True
        assert len(received) == 2
    finally:
        bridge.shutdown()
        bridge.server_close()


def test_item4_engineering_guardrails_advisories_cover_excavation_brittle_split_and_gripper():
    guardrails = integration_tools.ENGINEERING_GUARDRAILS
    assert 'loads.geostatic' in guardrails['geotechnical_staged_excavation']
    assert 'reset_displacement' in guardrails['geotechnical_staged_excavation']
    assert 'mpm.split' in guardrails['brittle_fracture_boundary']
    assert 'gripper_and_prestretch_verification' not in guardrails

    # 1. Staged excavation without geostatic / reset_displacement warns
    unbalanced_excavation = {
        'loads': {'gravity': [0.0, -9.81, 0.0]},
        'stages': [
            {'name': 'gravity_drop', 'end_time': 1.0, 'active_regions': ['rock', 'tunnel_core']},
            {'name': 'excavate_core', 'end_time': 2.0, 'active_regions': ['rock']},
        ],
    }
    adv1 = integration_tools.evaluate_modeling_guardrails(unbalanced_excavation)
    codes1 = {item['code'] for item in adv1}
    assert 'GEOSTATIC_EQUILIBRIUM_RECOMMENDED' in codes1

    # Once loads.geostatic.enabled is True, warning is resolved
    balanced_excavation = {
        **unbalanced_excavation,
        'loads': {'gravity': [0.0, -9.81, 0.0], 'geostatic': {'enabled': True, 'rebalance_steps': 50}},
    }
    adv2 = integration_tools.evaluate_modeling_guardrails(balanced_excavation)
    assert 'GEOSTATIC_EQUILIBRIUM_RECOMMENDED' not in {item['code'] for item in adv2}

    # 2. mpm.split enabled + rigid gripper + initial_stress triggers capability boundary & verification advisories
    brittle_and_gripper = {
        'mpm': {'split': {'enabled': True}, 'initial_stress': [1.0e5, 0.0, 0.0, 0.0, 0.0, 0.0]},
        'rigids': [{'name': 'left_finger'}, {'name': 'right_finger'}],
    }
    adv3 = integration_tools.evaluate_modeling_guardrails(brittle_and_gripper)
    codes3 = {item['code'] for item in adv3}
    assert 'MPM_SPLIT_CAPABILITY_BOUNDARY' in codes3
    assert 'POST_SOLVE_MECHANICAL_VERIFICATION' not in codes3
