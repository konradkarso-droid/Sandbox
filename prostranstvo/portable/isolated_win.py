"""One private embedded Python worker per order, with no AppContainer capabilities."""
from contextlib import contextmanager, ExitStack
import ctypes as c
from ctypes import wintypes as w
import msvcrt
import os
from pathlib import Path
import shutil
import socket
import subprocess
import sys
import tempfile
import uuid

K = c.WinDLL("kernel32", use_last_error=True)
A = c.WinDLL("advapi32", use_last_error=True)
U = c.WinDLL("userenv", use_last_error=True)
HANDLE, PTR, SIZE, DWORD = w.HANDLE, c.c_void_p, c.c_size_t, w.DWORD
P, D = c.POINTER(PTR), c.POINTER(DWORD)


def api(dll, name, result, *args):
    f = getattr(dll, name)
    f.restype, f.argtypes = result, args
    return f


def require(ok):
    if not ok:
        raise c.WinError(c.get_last_error())


class Startup(c.Structure):
    _fields_ = [("cb", DWORD), ("reserved", PTR), ("desktop", PTR), ("title", PTR),
                ("x", DWORD), ("y", DWORD), ("cx", DWORD), ("cy", DWORD),
                ("cols", DWORD), ("rows", DWORD), ("fill", DWORD), ("flags", DWORD),
                ("show", w.WORD), ("reserved2", w.WORD), ("extra", PTR),
                ("stdin", HANDLE), ("stdout", HANDLE), ("stderr", HANDLE), ("attrs", PTR)]


class Process(c.Structure):
    _fields_ = [("process", HANDLE), ("thread", HANDLE), ("pid", DWORD), ("tid", DWORD)]


class Caps(c.Structure):
    _fields_ = [("sid", PTR), ("caps", PTR), ("count", DWORD), ("reserved", DWORD)]


class JobLimits(c.Structure):
    _fields_ = [("process_time", c.c_longlong), ("job_time", c.c_longlong), ("flags", DWORD),
                ("min_ws", SIZE), ("max_ws", SIZE), ("active", DWORD), ("affinity", SIZE),
                ("priority", DWORD), ("scheduling", DWORD), ("io", c.c_ulonglong * 6),
                ("memory", SIZE), ("job_memory", SIZE), ("peak", SIZE), ("job_peak", SIZE)]


close = api(K, "CloseHandle", w.BOOL, HANDLE)
current = api(K, "GetCurrentProcess", HANDLE)
in_job = api(K, "IsProcessInJob", w.BOOL, HANDLE, HANDLE, c.POINTER(w.BOOL))
open_token = api(A, "OpenProcessToken", w.BOOL, HANDLE, DWORD, P)
get_token = api(A, "GetTokenInformation", w.BOOL, HANDLE, DWORD, PTR, DWORD, D)
equal_sid = api(A, "EqualSid", w.BOOL, PTR, PTR)
create_profile = api(U, "CreateAppContainerProfile", c.c_long, w.LPCWSTR, w.LPCWSTR, w.LPCWSTR, PTR, DWORD, P)
delete_profile = api(U, "DeleteAppContainerProfile", c.c_long, w.LPCWSTR)
free_sid = api(A, "FreeSid", PTR, PTR)
sid_string = api(A, "ConvertSidToStringSidW", w.BOOL, PTR, P)
local_free = api(K, "LocalFree", PTR, PTR)
make_job = api(K, "CreateJobObjectW", HANDLE, PTR, w.LPCWSTR)
set_job = api(K, "SetInformationJobObject", w.BOOL, HANDLE, c.c_int, PTR, DWORD)
init_attrs = api(K, "InitializeProcThreadAttributeList", w.BOOL, PTR, DWORD, DWORD, c.POINTER(SIZE))
update_attr = api(K, "UpdateProcThreadAttribute", w.BOOL, PTR, DWORD, SIZE, PTR, SIZE, PTR, PTR)
delete_attrs = api(K, "DeleteProcThreadAttributeList", None, PTR)
create = api(K, "CreateProcessW", w.BOOL, w.LPCWSTR, w.LPWSTR, PTR, PTR, w.BOOL, DWORD, PTR,
             w.LPCWSTR, c.POINTER(Startup), c.POINTER(Process))
resume = api(K, "ResumeThread", DWORD, HANDLE)
wait = api(K, "WaitForSingleObject", DWORD, HANDLE, DWORD)
exit_code = api(K, "GetExitCodeProcess", w.BOOL, HANDLE, D)
terminate = api(K, "TerminateJobObject", w.BOOL, HANDLE, w.UINT)


def restricted(process=None, job=None, sid=None):
    """The broker checks the suspended child. The worker also rechecks its own token."""
    proc = process or current()
    found = w.BOOL()
    require(in_job(proc, job, c.byref(found)))
    if not found.value:
        return False
    token, size = HANDLE(), DWORD()
    require(open_token(proc, 0x0008, c.byref(token)))  # TOKEN_QUERY
    try:
        # TokenIsAppContainer, TokenCapabilities, TokenAppContainerSid.
        flag = DWORD()
        require(get_token(token, 29, c.byref(flag), c.sizeof(flag), c.byref(size)))
        info = c.create_string_buffer(4096)
        require(get_token(token, 30, info, c.sizeof(info), c.byref(size)))
        if not flag.value or DWORD.from_buffer(info).value != 0:
            return False
        if sid is None:
            return True
        require(get_token(token, 31, info, c.sizeof(info), c.byref(size)))
        package = PTR.from_buffer(info)
        return bool(package.value and equal_sid(sid, package))
    finally:
        close(token)


@contextmanager
def profile():
    name = "Forge.Check." + uuid.uuid4().hex
    sid = PTR()
    result = create_profile(name, name, "Forge INT1", None, 0, c.byref(sid))
    if result != 0:
        raise RuntimeError(f"profile-{result & 0xffffffff:08x}")
    try:
        address = PTR()
        require(sid_string(sid, c.byref(address)))
        try:
            label = c.wstring_at(address)
        finally:
            local_free(address)
        yield sid, label
    finally:
        free_sid(sid)
        result = delete_profile(name)
        if result != 0:
            raise RuntimeError(f"profile-cleanup-{result & 0xffffffff:08x}")


class Security(c.Structure):
    _fields_ = [("length", DWORD), ("descriptor", PTR), ("inherit", w.BOOL)]


def private_desktop(stack, label):
    """Use disposable UI objects. Never change ACLs on the user's desktop."""
    ui = c.WinDLL("user32", use_last_error=True)
    station = api(ui, "GetProcessWindowStation", HANDLE)
    set_station = api(ui, "SetProcessWindowStation", w.BOOL, HANDLE)
    info = api(ui, "GetUserObjectInformationW", w.BOOL, HANDLE, c.c_int, PTR, DWORD, D)
    make_station = api(ui, "CreateWindowStationW", HANDLE, w.LPCWSTR, DWORD, DWORD, PTR)
    make_desktop = api(ui, "CreateDesktopW", HANDLE, w.LPCWSTR, PTR, PTR, DWORD, DWORD, PTR)
    release_station = api(ui, "CloseWindowStation", w.BOOL, HANDLE)
    release_desktop = api(ui, "CloseDesktop", w.BOOL, HANDLE)
    convert = api(A, "ConvertStringSecurityDescriptorToSecurityDescriptorW",
                  w.BOOL, w.LPCWSTR, DWORD, P, D)
    token, size = HANDLE(), DWORD()
    require(open_token(current(), 0x0008, c.byref(token)))
    try:
        user, address = c.create_string_buffer(4096), PTR()
        require(get_token(token, 1, user, c.sizeof(user), c.byref(size)))  # TokenUser
        require(sid_string(PTR.from_buffer(user), c.byref(address)))
        try:
            owner = c.wstring_at(address)
        finally:
            local_free(address)
    finally:
        close(token)

    def security(mask):
        # Only the launching account, SYSTEM and this single disposable package.
        sddl = f"D:P(A;;GA;;;SY)(A;;GA;;;{owner})(A;;{mask};;;{label})S:(ML;;NW;;;LW)"
        descriptor = PTR()
        require(convert(sddl, 1, c.byref(descriptor), None))
        stack.callback(local_free, descriptor)
        return Security(c.sizeof(Security), descriptor, False)

    original = station()
    require(original)
    flags = (DWORD * 3)()
    require(info(original, 1, flags, c.sizeof(flags), c.byref(size)))  # UOI_FLAGS
    name = "Forge" + uuid.uuid4().hex
    # In a service session (including hosted CI) the inherited station is private
    # to the service. Create a new, noninteractive station for this worker only.
    visible = flags[2] & 1
    if not visible:
        attributes = security("0x20327")
        fresh = make_station(name, 1, 0xF037F, c.byref(attributes))  # CWF_CREATE_ONLY
        require(fresh)
        stack.callback(release_station, fresh)
        require(set_station(fresh))
    try:
        attributes = security("0x200c7")  # no desktop switch, journal or hooks
        desktop = make_desktop(name, None, None, 0, 0xF01FF, c.byref(attributes))
        require(desktop)
        stack.callback(release_desktop, desktop)
    finally:
        if not visible:
            require(set_station(original))
    return ("WinSta0" if visible else name) + "\\" + name


def job_object(stack, trial=None):
    job = make_job(None, None)
    require(job)
    stack.callback(close, job)
    limits = JobLimits()
    # PROCESS_TIME | ACTIVE_PROCESS | JOB_MEMORY | KILL_ON_JOB_CLOSE. No breakaway.
    limits.flags = 0x2 | 0x8 | 0x200 | 0x2000
    limits.active = 1
    limits.process_time = (120 if trial else 5) * 10_000_000
    limits.job_memory = (6144 if trial else 256) << 20
    require(set_job(job, 9, c.byref(limits), c.sizeof(limits)))
    return job


def start(stack, folder, job, sid, port, incoming, outgoing, errors, desktop, trial=None):
    inherited = [msvcrt.get_osfhandle(fd) for fd in (incoming, outgoing, errors)]
    if trial:
        inherited.append(trial.handle)
    handles = (HANDLE * len(inherited))(*inherited)
    attributes = (
        (0x20002, handles),                      # HANDLE_LIST
        (0x20009, Caps(sid, None, 0, 0)),        # SECURITY_CAPABILITIES
        (0x2000D, HANDLE(job)),                  # JOB_LIST, atomic assignment
        (0x2000E, DWORD(1)),                     # CHILD_PROCESS_POLICY, restricted
    )
    needed = SIZE()
    init_attrs(None, len(attributes), 0, c.byref(needed))
    require(needed.value)
    attrs = c.create_string_buffer(needed.value)
    require(init_attrs(attrs, len(attributes), 0, c.byref(needed)))
    try:
        for key, value in attributes:
            require(update_attr(attrs, 0, key, c.byref(value), c.sizeof(value), None, None))
        info, proc = Startup(), Process()
        info.cb, info.attrs, info.flags = c.sizeof(info), c.addressof(attrs), 0x100
        ui_name = c.create_unicode_buffer(desktop)
        info.desktop = c.addressof(ui_name)
        info.stdin, info.stdout, info.stderr = handles[0], handles[1], handles[2]
        exe = str(folder / "python.exe")
        argv = c.create_unicode_buffer(subprocess.list2cmdline(
            [exe, "-I", "-S", "-B", str(folder / "worker.py"), str(port)] +
            ([str(trial.handle)] if trial else [])))
        system = Path(os.environ["SystemRoot"])
        # Windows derives the disposable profile from LOCALAPPDATA at CreateProcessW.
        # Supply this one path explicitly. Never inherit the broker's full environment.
        local = os.environ.get("LOCALAPPDATA", "")
        if not Path(local).is_absolute():
            raise RuntimeError("no-localappdata")
        settings = {"LOCALAPPDATA": local, "PATH": system / "System32",
                    "SystemDrive": system.drive, "SystemRoot": system,
                    "TEMP": folder, "TMP": folder, "windir": system}
        if trial:
            settings.update(CUDA_VISIBLE_DEVICES=trial.uuid, CUDA_CACHE_DISABLE="1", OMP_NUM_THREADS="1")
        env = c.create_unicode_buffer("".join(f"{name}={value}\0" for name, value in sorted(settings.items())) + "\0")
        # SUSPENDED | UNICODE_ENVIRONMENT | EXTENDED_STARTUPINFO_PRESENT | DETACHED_PROCESS
        flags = 0x4 | 0x400 | 0x80000 | 0x8
        for handle in handles:
            os.set_handle_inheritable(handle, True)
        try:
            require(create(exe, argv, None, None, True, flags, env, str(folder),
                           c.byref(info), c.byref(proc)))
            stack.callback(close, proc.process)
            stack.callback(close, proc.thread)
        finally:
            for handle in handles:
                os.set_handle_inheritable(handle, False)
    finally:
        delete_attrs(attrs)
    if not restricted(proc.process, job, sid):
        raise RuntimeError("unconfined-token")
    return proc


def one(folder, sid, label, port, data, trial=None):
    with ExitStack() as stack:
        desktop = private_desktop(stack, label)
        job = job_object(stack, trial)
        read, write = os.pipe()
        incoming = stack.enter_context(os.fdopen(read, "rb", buffering=0))
        sender = stack.enter_context(os.fdopen(write, "wb", buffering=0))
        read, write = os.pipe()
        receiver = stack.enter_context(os.fdopen(read, "rb", buffering=0))
        outgoing = stack.enter_context(os.fdopen(write, "wb", buffering=0))
        # As on Linux, only stdout carries the protocol. Never send diagnostics
        # (which can include OS paths) back to the caller or parse them as answers.
        errors = stack.enter_context(open(os.devnull, "wb", buffering=0))
        proc = start(stack, folder, job, sid, port, incoming.fileno(), outgoing.fileno(),
                     errors.fileno(), desktop, trial)
        incoming.close()
        outgoing.close()
        try:
            if len(data) > 1024 or sender.write(data) != len(data):
                raise RuntimeError("delivery")
            sender.close()
            if trial:
                trial.check()
            if resume(proc.thread) != 1:
                raise RuntimeError("resume")
            if trial:
                while True:
                    trial.check()
                    result = wait(proc.process, 200)
                    if result == 0:
                        break
                    if result != 258:  # WAIT_TIMEOUT
                        raise RuntimeError("wait")
            elif wait(proc.process, 15000) != 0:
                raise RuntimeError("deadline")
            code = DWORD()
            require(exit_code(proc.process, c.byref(code)))
            return code.value, receiver.read(257)
        finally:
            if wait(proc.process, 0) != 0:
                terminate(job, 2)
                wait(proc.process, 2000)


def windows(data, trial=None):
    if c.sizeof(PTR) != 8 or c.sizeof(JobLimits) != 144 or c.sizeof(Startup) != 112:
        raise RuntimeError("windows-layout")
    here = Path(__file__).resolve().parent
    runtime = here.parent / "runtime"
    # Never grant permissions on the installation or project. All rights below concern
    # a new throwaway directory. The private sibling is the negative control.
    with profile() as (sid, label), tempfile.TemporaryDirectory(prefix="forge-") as raw:
        root = Path(raw)
        (root / "private.txt").write_bytes(os.urandom(16))
        folder = root / "worker"
        folder.mkdir()
        tool = Path(os.environ["SystemRoot"]) / "System32/icacls.exe"
        subprocess.run([str(tool), str(folder), "/grant", f"*{label}:(OI)(CI)(RX)"],
                       check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=10)
        for name in ("python.exe", "python314.dll", "python314.zip", "python314._pth",
                     "vcruntime140.dll", "vcruntime140_1.dll", "libffi-8.dll", "_ctypes.pyd",
                     "_socket.pyd", "select.pyd"):
            shutil.copyfile(runtime / name, folder / name)
        for name in ("chain.py", "worker.py", "isolated_win.py"):
            shutil.copyfile(here / name, folder / name)
        if trial:
            trial.stage(folder)
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as listener:
            listener.bind(("127.0.0.1", 0))
            listener.listen(2)
            listener.settimeout(2)
            address = listener.getsockname()
            # Prove an ordinary process can connect at this instant. No external traffic.
            with socket.create_connection(address, timeout=2), listener.accept()[0]:
                pass
            result = one(folder, sid, label, address[1], data, trial)
            listener.setblocking(False)
            try:
                connection, _ = listener.accept()
            except BlockingIOError:
                return result
            connection.close()
            raise RuntimeError("unexpected-connection")
