"""Failure classification at the public vendor-process boundary; no vendor runs."""
from pathlib import Path
import threading
from unittest.mock import patch

import pytest

from tianix_compute.process import run_vendor


LICENSE_UNAVAILABLE = '当前求解模块的运行许可不可用'


def failed_vendor(tmp_path, log):
    class ExitedProcess:
        returncode = 1

        def poll(self):
            return self.returncode

    def start(argv, **kwargs):
        kwargs['stdout'].write(log)
        return ExitedProcess()

    with patch('tianix_compute.process.vendor_command', return_value=['vendor.exe']), \
            patch('tianix_compute.process.subprocess.Popen', side_effect=start) as launched:
        with pytest.raises(ValueError) as failure:
            run_vendor(['vendor.exe'], tmp_path, 'datacheck.log', 10, threading.Event())
        launched.assert_called_once()
    assert (tmp_path / 'datacheck.log').read_bytes() == log
    return str(failure.value)


def test_actual_checkout_then_compiler_failure_is_not_a_license_failure(tmp_path):
    # Exact preserved public A02 datacheck trace: checkout succeeded, ifort was
    # unavailable, then Abaqus reported user-subroutine compilation failure.
    fixture = Path(__file__).parent / 'fixtures/abaqus_checkout_then_compilation_failure.log'
    message = failed_vendor(tmp_path, fixture.read_bytes())
    assert LICENSE_UNAVAILABLE not in message
    assert '求解器执行失败' in message


@pytest.mark.parametrize('failure', [
    'Abaqus Error: Problem during compilation - material.for',
    'Abaqus Error: Cannot open mesh.inc',
    'Abaqus Error: Access denied while writing model.odb',
    'Abaqus Error: Material definition failed',
    'Abaqus Error: Requested output is not available',
])
def test_successful_checkout_does_not_classify_an_unrelated_failure(tmp_path, failure):
    log = ('Abaqus License Manager checked out the following licenses:\n'
           'Abaqus/Standard checked out 5 tokens from Flexnet server localhost.\n'
           '<9994 out of 9999 licenses remain available>.\n' + failure + '\n').encode()
    assert LICENSE_UNAVAILABLE not in failed_vendor(tmp_path, log)


@pytest.mark.parametrize('failure', [
    'Abaqus Error: License for standard is not available.',
    'License checkout failed.',
    'FlexNet Licensing error:-97,121.\nCheck the license server.',
    'Cannot connect to license server system.',
    'License request denied by DSLS.',
    'Licensed number of users already reached.',
    'No licenses available for Abaqus/Standard.',
])
def test_explicit_license_failure_remains_actionable(tmp_path, failure):
    assert LICENSE_UNAVAILABLE in failed_vendor(tmp_path, failure.encode())


def test_successful_earlier_checkout_does_not_hide_a_later_license_failure(tmp_path):
    log = (b'Abaqus License Manager checked out the following licenses:\n'
           b'Abaqus/Standard checked out 5 tokens.\n'
           b'License request for another feature denied.\n')
    assert LICENSE_UNAVAILABLE in failed_vendor(tmp_path, log)


def test_preflight_preserves_compilation_log_and_correct_diagnostic_summary(tmp_path):
    from tianix_compute.store import ComputeStore

    fixture = Path(__file__).parent / 'fixtures/abaqus_checkout_then_compilation_failure.log'
    log = fixture.read_bytes()
    store = ComputeStore(tmp_path / 'service', 'http://127.0.0.1:9', 'test-only-token-long')
    store.data['installations']['test-abaqus'] = dict(
        id='test-abaqus', adapter='abaqus', executable='test.exe',
        version='test', label='test', status='ready',
    )
    workspace = store.register(tmp_path / 'project')
    model = {'schema_version': 'abaqus-deck/v1',
             'deck': '*HEADING\n*NODE\n1,0,0,0\n*STEP\n*STATIC\n*END STEP\n'}
    uploaded = store.upload(workspace['workspace_id'], model)
    validation = store.validate(workspace['workspace_id'], uploaded['file_id'], 'test-abaqus')
    source = Path(store.data['validations'][validation['validation_id']]['path']) / 'model.inp'
    original = source.read_bytes()

    def failed_preflight(installation, work, run, progress):
        # The vendor callback remains entirely mocked; exercise the real
        # run_vendor -> store.preflight exception/report boundary.
        message = failed_vendor(work, log)
        raise ValueError(message)

    store.adapters['abaqus'].preflight = failed_preflight
    try:
        result = store.preflight(workspace['workspace_id'], validation['validation_id'])
        assert result['status'] == 'failed'
        assert LICENSE_UNAVAILABLE not in result['diagnostics']
        assert 'Problem during compilation' in result['diagnostics']
        assert result['diagnostic_summary']['category'] == 'solver_diagnostic'
        raw = tmp_path / 'project' / result['artifacts'][1]
        assert raw.read_bytes() == log
        assert source.read_bytes() == original
    finally:
        store.close()
