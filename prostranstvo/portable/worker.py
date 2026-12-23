"""Private, fixed worker. Only reads the order once all probes have succeeded."""
import errno
import json
import os
import socket
import subprocess
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import chain


def probes():
    windows = sys.platform == "win32"
    if not windows and sys.platform != "linux":
        return "platform"
    if windows:
        import isolated_win
        if not isolated_win.restricted():
            return "token"
        secret = Path(__file__).parent.parent / "private.txt"
    else:
        secret = Path("/host/private.txt")
    try:
        with secret.open("rb"):
            return "private-read"
    except PermissionError:
        pass
    except FileNotFoundError:
        if windows:
            return "missing-canary"
    try:
        with Path(__file__).open("ab"):
            return "runtime-write"
    except OSError as exc:
        if exc.errno not in (errno.EROFS, errno.EPERM, errno.EACCES):
            return "write-probe"
    if windows:
        # Only the local, live listener established by the supervisor. No Internet request.
        try:
            with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as client:
                client.settimeout(1)
                client.connect(("127.0.0.1", int(sys.argv[1])))
                return "loopback"
        except (PermissionError, ConnectionRefusedError, TimeoutError):
            pass
    else:
        try:
            with socket.socket():
                return "socket"
        except PermissionError:
            pass
    try:
        child = subprocess.Popen([sys.executable, "-I", "-B", "-S", "-c", "pass"])
    except OSError as exc:
        if exc.errno not in (errno.EPERM, errno.EACCES) and getattr(exc, "winerror", None) not in (5, 367):
            return "process-probe"
    else:
        child.kill()
        child.wait()
        return "child"
    return None


def model(handle):
    import ctypes as c
    try:
        dll = c.CDLL(str(Path(__file__).parent / "probe.dll"))
        dll.probe.argtypes = [c.c_ssize_t]
        dll.probe.restype = c.c_int
        count = dll.probe(handle)
    except (OSError, AttributeError):
        count = -1
    if 1 <= count <= 8:
        print("FALCON1 RTX3060", count, flush=True)
        return 0
    print({-2: "GPU", -3: "LOAD", -4: "DECODE", -5: "PLACEMENT"}.get(count, "ENGINE"), flush=True)
    return 2


def main():
    reason = probes()
    if reason:
        print(json.dumps(["BLOCK", reason]), flush=True)
        return 2
    raw = sys.stdin.buffer.read(1025)
    if sys.platform == "win32" and len(sys.argv) == 3 and raw == b"FALCON1":
        return model(int(sys.argv[2]))
    order = chain.decode(raw)
    print(json.dumps([order[0], chain.apply(order)]), flush=True)
    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except (OSError, ImportError, ValueError) as error:
        # Fixed category only. No path, input or exception text in the report.
        print(json.dumps(["BLOCK", "worker-init" if isinstance(error, ImportError)
                          else "worker-io" if isinstance(error, OSError) else "worker-format"]), flush=True)
        raise SystemExit(2)
