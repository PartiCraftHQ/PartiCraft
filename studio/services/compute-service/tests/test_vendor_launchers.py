"""Real Windows transport tests using only self-authored BAT/Python fixtures."""
import json
import ctypes
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import threading
import unittest
from unittest.mock import patch

from tianix_compute.process import Cancelled, run_vendor, vendor_command


@unittest.skipUnless(os.name == 'nt', 'Windows batch entry point semantics')
class VendorLauncherTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(
            prefix='owned launcher & 中文 ', dir=os.environ.get('PARTICRAFT_TEST_TMPDIR'))
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.capture = self.root / 'capture.py'
        self.capture.write_text(
            "import json,os,sys;from pathlib import Path;"
            "Path(sys.argv[1]).write_text(json.dumps(dict(args=sys.argv[2:],"
            "initialized=os.environ.get('QA_VENDOR_INITIALIZED'),"
            "compiler={k:os.environ.get(k) for k in ['VS2022INSTALLDIR','INCLUDE','LIB','LIBPATH','ONEAPI_ROOT']},"
            "secrets_present=[k for k in ['OPENAI_API_KEY','DEEPSEEK_API_KEY','ABAQUS_API_KEY','SIMULIA_TOKEN','UNRELATED_VALUE'] if k in os.environ]),ensure_ascii=False),encoding='utf8')",
            encoding='utf-8')

    def launcher(self, suffix='.bat', nested=True):
        variables = self.root / 'compiler initialization & 中文.bat'
        variables.write_text('@set "QA_VENDOR_INITIALIZED=applied by actual nested BAT"\r\n',
                             encoding='mbcs', newline='')
        launcher = self.root / ('selected launcher & 中文' + suffix)
        initialization = ('call "' + str(variables) + '"\r\n' if nested else
                          'set "QA_VENDOR_INITIALIZED=applied by actual nested BAT"\r\n')
        launcher.write_text(
            '@echo off\r\nsetlocal DisableDelayedExpansion\r\n' + initialization +
            '"' + sys.executable + '" -I -B -X utf8 "' + str(self.capture) + '" %*\r\n',
            encoding='mbcs', newline='')
        return launcher

    def run_capture(self, launcher, arguments=(), environment=None):
        target = self.root / 'actual-captured-argv.json'
        with patch.dict(os.environ, environment or {}):
            run_vendor([str(launcher), str(target), *arguments], self.root, 'process.log', 10, threading.Event())
        self.assertEqual((self.root / 'process.log').read_bytes(), b'')
        return json.loads(target.read_text(encoding='utf-8'))

    def test_full_selected_batch_runs_nested_environment_initialization(self):
        actual = self.run_capture(self.launcher(), ['job=model', 'datacheck'])
        self.assertEqual(actual['initialized'], 'applied by actual nested BAT')
        self.assertEqual(actual['args'], ['job=model', 'datacheck'])

    def test_arguments_survive_cmd_and_batch_forwarding_without_command_execution(self):
        arguments = [
            'plain', '中文 空格', 'input=a & b.inp', 'x|y', 'x<y', 'x>y', '%USERNAME%',
            '50%', 'a!b', 'a^b', '(x)', 'a,b;c', 'a"b', 'trailing\\', '', 'a\\"b',
            'quote" & echo INJECTED>INJECTION.txt & rem "',
        ]
        actual = self.run_capture(self.launcher(), arguments)
        self.assertEqual(actual['args'], arguments)
        self.assertFalse((self.root / 'INJECTION.txt').exists())

    def test_cmd_entry_point_has_the_same_full_script_semantics(self):
        actual = self.run_capture(self.launcher('.cmd'), ['user=中文 文件.for'])
        self.assertEqual(actual['initialized'], 'applied by actual nested BAT')
        self.assertEqual(actual['args'], ['user=中文 文件.for'])

    def test_simple_batch_without_nested_call_retains_literal_arguments(self):
        arguments = ['x&y', '%USERNAME%', 'a!b', 'a"b', 'tail\\']
        self.assertEqual(self.run_capture(self.launcher(nested=False), arguments)['args'], arguments)

    def test_compiler_paths_survive_but_api_credentials_do_not(self):
        compiler = dict(VS2022INSTALLDIR='D:\\nondefault VS', INCLUDE='D:\\include one;D:\\include two',
                        LIB='D:\\compiler lib', LIBPATH='D:\\library path', ONEAPI_ROOT='D:\\oneAPI')
        environment = dict(compiler, OPENAI_API_KEY='qa-only-never-real', DEEPSEEK_API_KEY='qa-only',
                           ABAQUS_API_KEY='qa-only', SIMULIA_TOKEN='qa-only', UNRELATED_VALUE='qa-only')
        actual = self.run_capture(self.launcher(), environment=environment)
        self.assertEqual(actual['compiler'], compiler)
        self.assertEqual(actual['secrets_present'], [])

    def test_explicit_compiler_environment_is_filtered_and_does_not_mutate_parent(self):
        target = self.root / 'explicit-environment.json'
        original = dict(os.environ)
        compiler = dict(VS2022INSTALLDIR='D:\\selected VS', INCLUDE='D:\\selected include',
                        LIB='D:\\selected lib', LIBPATH='D:\\selected library path',
                        ONEAPI_ROOT='D:\\selected oneAPI')
        run_vendor([str(self.launcher()), str(target)], self.root, 'process.log', 10,
                   threading.Event(), environment=dict(compiler,
                       OPENAI_API_KEY='qa-only', ABAQUS_API_KEY='qa-only',
                       SIMULIA_TOKEN='qa-only', UNRELATED_VALUE='qa-only'))
        actual = json.loads(target.read_text(encoding='utf-8'))
        self.assertEqual(actual['initialized'], 'applied by actual nested BAT')
        self.assertEqual(actual['compiler'], compiler)
        self.assertEqual(actual['secrets_present'], [])
        self.assertEqual(dict(os.environ), original)

    def configured_setup(self):
        setup_capture = self.root / 'setup-arguments.json'
        setup = self.root / 'selected initialization & 中文.cmd'
        setup.write_text(
            '@echo off\r\n"' + sys.executable + '" -I -B -X utf8 "' + str(self.capture) +
            '" "' + str(setup_capture) + '" %*\r\nset "QA_VENDOR_INITIALIZED=external setup applied"\r\nexit /b 0\r\n',
            encoding='mbcs', newline='')
        return setup, setup_capture

    def test_configured_setup_and_batch_keep_literal_argv_in_same_environment(self):
        setup, setup_capture = self.configured_setup()
        arguments = ['intel64', 'with space 中文', '%USERNAME%', '50%', 'a!b', 'a^b',
                     'x&y', 'x|y', 'x<y', 'x>y', '(x)', 'a,b;c', 'a"b', 'tail\\', '',
                     'quote" & echo INJECTED>INJECTION.txt & rem "']
        for suffix in ['.bat', '.cmd']:
            with self.subTest(suffix=suffix):
                target = self.root / ('configured-result' + suffix + '.json')
                launcher = self.root / ('configured launcher & 中文' + suffix)
                launcher.write_text('@echo off\r\n"' + sys.executable + '" -I -B -X utf8 "' +
                    str(self.capture) + '" %*\r\n', encoding='mbcs', newline='')
                run_vendor([str(launcher), str(target), *arguments], self.root,
                    'configured.log', 10, threading.Event(),
                    initialization=dict(script=str(setup), arguments=arguments))
                actual = json.loads(target.read_text(encoding='utf-8'))
                self.assertEqual(actual['initialized'], 'external setup applied')
                self.assertEqual(actual['args'], arguments)
                self.assertEqual(json.loads(setup_capture.read_text(encoding='utf-8'))['args'], arguments)
                self.assertFalse((self.root / 'INJECTION.txt').exists())

    def test_configured_setup_also_supports_a_direct_executable(self):
        setup, setup_capture = self.configured_setup()
        target = self.root / 'configured-exe.json'
        arguments = ['literal & % ! ^', 'a"b', '中文 空格', '', 'tail\\']
        run_vendor([sys.executable, '-I', '-B', '-X', 'utf8', str(self.capture), str(target), *arguments],
            self.root, 'configured.log', 10, threading.Event(),
            initialization=dict(script=str(setup), arguments=['with space']))
        actual = json.loads(target.read_text(encoding='utf-8'))
        self.assertEqual(actual['args'], arguments)
        self.assertEqual(actual['initialized'], 'external setup applied')
        self.assertEqual(json.loads(setup_capture.read_text(encoding='utf-8'))['args'], ['with space'])

    def test_failed_setup_does_not_start_vendor_and_keeps_setup_log(self):
        setup = self.root / 'failed setup.cmd'
        setup.write_text('@echo off\r\necho SETUP_FAILED\r\nexit /b 9\r\n', encoding='ascii', newline='')
        target = self.root / 'must-not-start.json'
        with self.assertRaisesRegex(ValueError, '求解器执行失败'):
            run_vendor([str(self.launcher()), str(target)], self.root, 'setup.log', 10,
                threading.Event(), initialization=dict(script=str(setup), arguments=[]))
        self.assertFalse(target.exists())
        self.assertIn(b'SETUP_FAILED', (self.root / 'setup.log').read_bytes())

    def check_setup_directory_restoration(self, batch):
        environment_directory = self.root / 'compiler working directory & 中文'
        environment_directory.mkdir()
        (self.root / 'model.inp').write_text('OWNED JOB INPUT', encoding='utf-8')
        (environment_directory / 'model.inp').write_text('DIFFERENT DIRECTORY INPUT', encoding='utf-8')
        setup = self.root / 'setup changing directory.cmd'
        setup.write_text('@echo off\r\ncd /d "' + str(environment_directory) +
            '"\r\nset "QA_VENDOR_INITIALIZED=setup changed cwd"\r\nexit /b 0\r\n',
            encoding='mbcs', newline='')
        observation = self.root / 'actual-cwd.json'
        capture = self.root / 'capture-job-cwd.py'
        capture.write_text('import json,os,sys;from pathlib import Path;'
            'Path(sys.argv[1]).write_text(json.dumps(dict(cwd=os.getcwd(),'
            'input=Path("model.inp").read_text(encoding="utf-8"),'
            'initialized=os.environ.get("QA_VENDOR_INITIALIZED"))),encoding="utf-8")',
            encoding='utf-8')
        command = [sys.executable, '-I', '-B', '-X', 'utf8', str(capture), str(observation)]
        if batch:
            launcher = self.root / 'vendor reading relative input & 中文.bat'
            launcher.write_text('@echo off\r\n"' + sys.executable + '" -I -B -X utf8 "' +
                str(capture) + '" %*\r\n', encoding='mbcs', newline='')
            command = [str(launcher), str(observation)]
        parent_directory = Path.cwd()
        run_vendor(command, self.root, 'cwd.log', 10, threading.Event(),
            initialization=dict(script=str(setup), arguments=[]))
        self.assertEqual(Path.cwd(), parent_directory)
        actual = json.loads(observation.read_text(encoding='utf-8'))
        self.assertEqual(Path(actual['cwd']), self.root)
        self.assertEqual(actual['input'], 'OWNED JOB INPUT')
        self.assertEqual(actual['initialized'], 'setup changed cwd')

    def test_setup_changing_directory_restores_job_cwd_before_batch_vendor(self):
        self.check_setup_directory_restoration(batch=True)

    def test_setup_changing_directory_restores_job_cwd_before_exe_vendor(self):
        self.check_setup_directory_restoration(batch=False)

    def test_invalid_setup_is_rejected_without_starting_a_process(self):
        setup, _ = self.configured_setup()
        for configuration in [dict(script='relative.cmd'), dict(script=str(setup), arguments='x64'),
                              dict(script=str(setup), arguments=['x64\necho INJECTED'])]:
            with self.subTest(configuration=configuration), patch('tianix_compute.process.subprocess.Popen') as launch:
                with self.assertRaises(ValueError):
                    run_vendor([str(self.launcher())], self.root, 'invalid.log', 10,
                        threading.Event(), initialization=configuration)
                launch.assert_not_called()

    def test_direct_executable_preserves_argv_without_a_shell(self):
        target = self.root / 'exe-argv.json'
        arguments = ['literal & % ! ^', 'a"b', '中文 空格']
        command = [sys.executable, '-I', '-B', str(self.capture), str(target), *arguments]
        direct = vendor_command(command, {})
        # Managed development tools can be reached through a directory junction.
        # Verify executable identity while retaining exact argv/no-shell checks.
        self.assertEqual(len(direct), len(command))
        self.assertTrue(os.path.samefile(direct[0], command[0]))
        self.assertEqual(direct[1:], command[1:])
        run_vendor(command, self.root, 'process.log', 10, threading.Event())
        self.assertEqual(json.loads(target.read_text(encoding='utf-8'))['args'], arguments)

    def test_cancelled_task_never_starts_selected_script(self):
        target = self.root / 'must-not-exist.json'
        cancel = threading.Event(); cancel.set()
        with self.assertRaises(Cancelled):
            run_vendor([str(self.launcher()), str(target)], self.root, 'process.log', 10, cancel)
        self.assertFalse(target.exists())

    def test_nonzero_batch_failure_retains_raw_diagnostics(self):
        launcher = self.root / 'failed.bat'
        launcher.write_text('@echo off\r\necho OWNED_FIXTURE_FAILURE\r\nexit /b 7\r\n',
                            encoding='ascii', newline='')
        with self.assertRaisesRegex(ValueError, '求解器执行失败'):
            run_vendor([str(launcher)], self.root, 'process.log', 10, threading.Event())
        self.assertIn(b'OWNED_FIXTURE_FAILURE', (self.root / 'process.log').read_bytes())

    def test_batch_control_characters_are_not_treated_as_commands(self):
        for character in ['\n', '\r', '\0']:
            with self.subTest(character=repr(character)):
                with self.assertRaisesRegex(ValueError, '批处理参数'):
                    vendor_command([str(self.launcher()), 'arg' + character + 'echo INJECTED'], {})
        self.assertFalse((self.root / 'INJECTION.txt').exists())

    def test_batch_timeout_reclaims_its_child_without_stopping_an_unrelated_process(self):
        child_script = self.root / 'owned-wait.py'
        pid_file = self.root / 'owned-child.pid'
        child_script.write_text(
            "import os,time;from pathlib import Path;Path(" + repr(str(pid_file)) +
            ").write_text(str(os.getpid()));time.sleep(30)", encoding='utf-8')
        batch = self.root / 'owned-timeout.bat'
        batch.write_text('@echo off\r\n"' + sys.executable + '" -I -B "' + str(child_script) + '"\r\n',
                         encoding='mbcs', newline='')
        unrelated = subprocess.Popen([sys.executable, '-I', '-B', '-c', 'import time;time.sleep(30)'],
                                     creationflags=subprocess.CREATE_NO_WINDOW)
        try:
            with self.assertRaises(TimeoutError):
                run_vendor([str(batch)], self.root, 'process.log', 1, threading.Event())
            self.assertTrue(pid_file.exists(), 'Actual owned batch child must have started')
            kernel = ctypes.WinDLL('kernel32', use_last_error=True)
            kernel.OpenProcess.argtypes = [ctypes.c_ulong, ctypes.c_int, ctypes.c_ulong]
            kernel.OpenProcess.restype = ctypes.c_void_p
            kernel.GetExitCodeProcess.argtypes = [ctypes.c_void_p, ctypes.POINTER(ctypes.c_ulong)]
            kernel.CloseHandle.argtypes = [ctypes.c_void_p]
            handle = kernel.OpenProcess(0x1000, False, int(pid_file.read_text()))
            if handle:
                try:
                    code = ctypes.c_ulong()
                    self.assertTrue(kernel.GetExitCodeProcess(handle, ctypes.byref(code)))
                    self.assertNotEqual(code.value, 259)
                finally:
                    kernel.CloseHandle(handle)
            self.assertIsNone(unrelated.poll())
        finally:
            unrelated.terminate()
            unrelated.wait(timeout=10)


if __name__ == '__main__':
    unittest.main()
