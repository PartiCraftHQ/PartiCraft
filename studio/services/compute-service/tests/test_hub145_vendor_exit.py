"""Exercise real run_vendor classification with an already exited process."""
import threading
from unittest.mock import patch

import pytest

from tianix_compute.process import VendorProcessError, run_vendor


@pytest.mark.parametrize("rc,tail,code,classification", [
    (0xC0000005, "", "WORKER_EXITED", "access_violation"),
    (-1073741819, "", "WORKER_EXITED", "access_violation"),
    (137, "out of memory", "OUT_OF_MEMORY", "OOM"),
    (137, "terminated", "WORKER_EXITED", "nonzero_exit"),
    (9, "License checkout failed.", "LICENSE_UNAVAILABLE", "license_unavailable"),
])
def test_vendor_exit_retains_raw_code_without_exposing_log(tmp_path, rc, tail, code, classification):
    class Exited:
        returncode = rc

        def poll(self):
            return self.returncode

    def launch(*args, **kwargs):
        kwargs["stdout"].write(("PRIVATE_LOG\n" + tail).encode())
        return Exited()

    with patch("tianix_compute.process.vendor_command", return_value=["vendor.exe"]), \
            patch("tianix_compute.process.subprocess.Popen", side_effect=launch), \
            pytest.raises(VendorProcessError) as failure:
        run_vendor([], tmp_path, "vendor.log", 10, threading.Event())
    error = failure.value
    assert isinstance(error, ValueError)
    assert error.returncode == error.details["returncode"] == rc
    assert error.code == code
    assert error.classification == error.details["classification"] == classification
    assert "PRIVATE_LOG" not in str(error) + str(vars(error))
