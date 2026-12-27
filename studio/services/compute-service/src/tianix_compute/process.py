"""Run configured vendor entry points without inherited API credentials.

Executables receive argv directly. Windows BAT/CMD entry points retain their
complete initialization script and use escaped cmd transport, never a parsed
replacement executable that discards the selected launcher's setup.
"""
import os
from pathlib import Path
import re
import subprocess
import time

class Cancelled(Exception): pass

def _license_failure(message):
    # Successful checkout headers are normally followed by unrelated vendor
    # diagnostics. A failure must be associated with licensing on the same
    # diagnostic line, not with an error anywhere else in the log tail.
    subject = re.compile(r'\b(?:licen[sc](?:e[sd]?|ing)|flexnet|flexlm|dsls)\b', re.I)
    failure = re.compile(
        r'\b(?:not available|unavailable|denied|failed|cannot|could not|unable|error|'
        r'expired|invalid|not found|not responding|already reached)\b|\bno\s+licen[sc]es?\b',
        re.I,
    )
    return any(subject.search(line) and failure.search(line) for line in message.splitlines())


class VendorProcessError(ValueError):
    """Expose the native exit status without publishing the vendor log."""

    def __init__(self, returncode: int, log_tail: str):
        message = '求解器执行失败，请检查输入条件；详细诊断已保存到当前任务日志'
        self.returncode = returncode
        self.code = 'WORKER_EXITED'
        self.classification = 'nonzero_exit'
        source = 'returncode'
        # Windows launchers can expose either signed or unsigned NTSTATUS.
        if returncode & 0xFFFFFFFF == 0xC0000005:
            self.classification = 'access_violation'
        elif _license_failure(log_tail):
            self.code = 'LICENSE_UNAVAILABLE'
            self.classification = 'license_unavailable'
            source = 'log'
            message = '当前求解模块的运行许可不可用；请检查许可服务器或可用席位后重新检测。'
        elif re.search(r'\b(?:out of memory|oom(?:-kill(?:ed)?)?|cannot allocate memory)\b', log_tail, re.I):
            self.code = 'OUT_OF_MEMORY'
            self.classification = 'OOM'
            source = 'log'
            message = '求解器执行失败，任务日志报告内存不足。'
        self.details = dict(returncode=returncode, classification=self.classification, classification_source=source)
        super().__init__(message)


_CMD_META = re.compile(r'([()%!^"<>&|;, *?])')


def _batch_argument(value, *, forwarding=True):
    # First retain Windows executable argv quoting (including trailing slashes
    # and embedded quotes), then escape cmd and the selected batch's forwarding
    # layer. Delayed expansion is disabled to preserve literal exclamation marks.
    value = re.sub(r'(\\*)"', lambda match: match[1] * 2 + '\\"', value)
    value = re.sub(r'(\\*)$', lambda match: match[1] * 2, value)
    value = _CMD_META.sub(r'^\1', '"' + value + '"')
    return _CMD_META.sub(r'^\1', value) if forwarding else value


def _windows_program(executable, arguments):
    values = [str(value) for value in arguments]
    if any(character in str(executable) or any(character in value for value in values)
           for character in ('\0', '\r', '\n')):
        raise ValueError('Windows 批处理参数不能包含 NUL 或换行符')
    command = _CMD_META.sub(r'^\1', str(executable))
    if values:
        forwarding = executable.suffix.lower() in {'.bat', '.cmd'}
        command += ' ' + ' '.join(_batch_argument(value, forwarding=forwarding) for value in values)
    return command


def launch_configuration(value):
    """Validate an explicit installation launch setup without executing it."""
    if value is None:
        return None
    if not isinstance(value, dict) or set(value) - {'initialization'}:
        raise ValueError('启动设置仅支持可选初始化脚本')
    setup = value.get('initialization')
    if setup is None:
        return None
    if not isinstance(setup, dict) or set(setup) - {'script', 'arguments'}:
        raise ValueError('初始化设置需要脚本路径与参数数组')
    raw = setup.get('script')
    arguments = setup.get('arguments', [])
    if not isinstance(raw, str) or not raw or any(char in raw for char in '\0\r\n'):
        raise ValueError('初始化脚本路径无效')
    script = Path(raw)
    if not script.is_absolute() or not script.is_file() or script.suffix.lower() not in {'.bat', '.cmd'}:
        raise ValueError('请选择存在的 BAT 或 CMD 初始化脚本绝对路径')
    if not isinstance(arguments, list) or any(not isinstance(arg, str) or any(char in arg for char in '\0\r\n') for arg in arguments):
        raise ValueError('初始化脚本参数必须是无换行的字符串数组')
    return dict(initialization=dict(script=str(script.resolve()), arguments=list(arguments)))


def vendor_command(argv, env, *, initialization=None, directory=None):
    executable = Path(argv[0]).resolve()
    if not executable.is_file():
        raise ValueError('求解器执行入口无效')
    if initialization is not None:
        setup = launch_configuration(dict(initialization=initialization))['initialization']
        if os.name != 'nt':
            raise ValueError('Windows 初始化脚本需要 Windows 运行环境')
        if executable.suffix.lower() not in {'.exe', '.bat', '.cmd'}:
            raise ValueError('求解器执行入口无效')
        # Command-line chaining retains the setup's environment in this exact
        # cmd process. Adding another CALL layer would re-expand literal args.
        prefix = vendor_command([setup['script'], *setup['arguments']], env)
        # Setup scripts may cd into their installation. Relative input/job
        # paths still belong to the caller's work directory, not that setup.
        work = _batch_argument(str(Path(directory or Path.cwd()).resolve()), forwarding=False)
        return prefix[:-1] + ' && cd /d ' + work + ' && ' + _windows_program(executable, argv[1:]) + '"'
    if executable.suffix.lower() in {'.bat', '.cmd'}:
        if os.name != 'nt':
            raise ValueError('Windows 批处理启动入口需要 Windows 运行环境')
        command = _windows_program(executable, argv[1:])
        interpreter = Path(os.environ['SystemRoot']) / 'System32/cmd.exe'
        # A raw CreateProcess command line is deliberate: applying list2cmdline
        # to the already escaped /c program would introduce another argv quote
        # layer. No project argument is interpolated without cmd escaping.
        return subprocess.list2cmdline([str(interpreter), '/d', '/v:off', '/s', '/c']) + ' "' + command + '"'
    if executable.suffix.lower() != '.exe':
        raise ValueError('求解器执行入口无效')
    return [str(executable), *argv[1:]]


def _vendor_environment(source):
    allowed = {
        'PATH', 'SYSTEMROOT', 'WINDIR', 'TEMP', 'TMP', 'USERPROFILE', 'APPDATA',
        'LOCALAPPDATA', 'PROGRAMDATA', 'COMSPEC', 'HOMEDRIVE', 'HOMEPATH',
        'NUMBER_OF_PROCESSORS', 'PROCESSOR_ARCHITECTURE', 'LM_LICENSE_FILE',
        'ANSYSLMD_LICENSE_FILE', 'ANSYSLI_SERVERS', 'DSLS_CONFIG', 'DS_LICENSE_SERVER_CONFIG',
        'INCLUDE', 'LIB', 'LIBPATH', 'CPATH', 'C_INCLUDE_PATH', 'CPLUS_INCLUDE_PATH',
        'CL', '_CL_', 'LINK', '_LINK_', 'ONEAPI_ROOT', 'CMPLR_ROOT', 'VSINSTALLDIR',
        'VCINSTALLDIR', 'VCTOOLSINSTALLDIR', 'VISUALSTUDIOVERSION', 'VSCMD_VER',
        'VSCMD_ARG_HOST_ARCH', 'VSCMD_ARG_TGT_ARCH', 'VSCMD_ARG_APP_PLAT',
        'WINDOWSSDKDIR', 'WINDOWSSDKVERSION', 'WINDOWSSDKLIBVERSION',
        'UNIVERSALCRTSDKDIR', 'UCRTVERSION', 'WINDOWSLIBPATH', 'EXTENSIONSDKDIR',
    }
    compiler_root = re.compile(r'(?:VS\d{4}INSTALLDIR|IFORT_COMPILER\d+|IFX_COMPILER\d+)\Z')
    credentials = re.compile(r'KEY|TOKEN|SECRET|PASSWORD|CREDENTIAL', re.I)
    result = {}
    for name, value in source.items():
        upper = name.upper()
        if credentials.search(upper):
            continue
        if (upper in allowed or compiler_root.fullmatch(upper)
                or upper.startswith(('AWP_ROOT', 'ANSYS', 'ABAQUS', 'SIMULIA'))):
            result[name] = value
    result.update(
        ANS_CONSEC='YES',
        PYTHONIOENCODING='utf-8',
        NO_PROXY='127.0.0.1,localhost,::1',
        no_proxy='127.0.0.1,localhost,::1',
    )
    for blas_key in ('OPENBLAS_NUM_THREADS', 'OMP_NUM_THREADS', 'MKL_NUM_THREADS', 'NUMEXPR_NUM_THREADS'):
        result.setdefault(blas_key, '1')
    return result

def run_vendor(argv, directory, logfile, timeout, cancelled, *, environment=None, initialization=None):
    # A selected installation may supply its compiler initialization variables.
    # Apply them only to this child, with the same credential filter as inherited
    # variables. Existing callers retain their inherited environment behavior.
    source = dict(os.environ)
    if environment is not None:
        source.update({name.upper() if os.name == 'nt' else name: value
                       for name, value in environment.items()})
    env = _vendor_environment(source)
    argv=vendor_command(argv,env,initialization=initialization,directory=directory)
    if cancelled.is_set(): raise Cancelled('操作已取消')
    with (directory/logfile).open('wb') as output:
        process=subprocess.Popen(argv,cwd=directory,env=env,stdin=subprocess.DEVNULL,stdout=output,stderr=subprocess.STDOUT,
                                 creationflags=getattr(subprocess,'CREATE_NO_WINDOW',0))
        deadline=time.monotonic()+timeout
        try:
            while process.poll() is None:
                if cancelled.wait(.15): raise Cancelled('操作已取消')
                if time.monotonic()>deadline: raise TimeoutError('求解或许可等待超过时限，已停止该任务的进程')
            if process.returncode:
                output.flush()
                with (directory/logfile).open('rb') as diagnostic:
                    diagnostic.seek(max(0, (directory/logfile).stat().st_size - 32768))
                    log_tail = diagnostic.read().decode('utf8', errors='replace')
                raise VendorProcessError(process.returncode, log_tail)
        finally:
            # Native launchers can leave descendants after their own exit. /T
            # is scoped to this owned process and never matches executable names.
            if process.poll() is None:
                if os.name=='nt':
                    subprocess.run([str(Path(os.environ['SystemRoot'])/'System32/taskkill.exe'),'/PID',str(process.pid),'/T','/F'],stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL,creationflags=subprocess.CREATE_NO_WINDOW,timeout=15)
                else: process.kill()
                process.wait(timeout=15)
