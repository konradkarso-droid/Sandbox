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


def main():
    reason = probes()
    if reason:
        print(json.dumps(["BLOCK", reason]), flush=True)
        return 2
    order = chain.decode(sys.stdin.buffer.read(1025))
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
