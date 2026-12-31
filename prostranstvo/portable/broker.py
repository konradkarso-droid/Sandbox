"""Portable entry for one bounded action. No fallback to a plain subprocess."""
import json
from pathlib import Path
import platform
import subprocess
import sys

ROOT = Path(__file__).resolve().parent
if __name__ == "__main__":
    sys.path.insert(0, str(ROOT.parent))
from portable import chain


def linux(data):
    from app import model_sandbox as boundary
    mounts, python, _ = boundary._runtime()
    script = boundary.CONFINEMENT.format(memory=512 << 20)
    script += "\nrunpy.run_path('/model/worker.py', run_name='__main__')\n"
    command = [*boundary._prefix(), *mounts,
               "--ro-bind", str(boundary.SEAL), "/model/seal.py",
               "--ro-bind", str(ROOT / "worker.py"), "/model/worker.py",
               "--ro-bind", str(ROOT / "chain.py"), "/model/chain.py",
               "--remount-ro", "/", "--", python, "-I", "-B", "-S", "-c", script]
    result = subprocess.run(command, env={}, input=data, capture_output=True, timeout=15)
    return result.returncode, result.stdout


def execute(raw):
    order = chain.decode(raw)
    wire = json.dumps(order, separators=(",", ":")).encode("ascii")
    if sys.platform == "win32":
        from portable.isolated_win import windows
        code, out = windows(wire)
    elif sys.platform == "linux":
        code, out = linux(wire)
    else:
        raise RuntimeError("unsupported-platform")
    if not out or len(out) > 256:
        raise RuntimeError(f"worker-response-{code}")
    reply = json.loads(out.decode("ascii"))
    if (type(reply) is list and len(reply) == 2 and reply[0] == "BLOCK"
            and reply[1] in ("private-read", "runtime-write", "process-probe", "loopback", "token",
                             "socket", "child", "missing-canary", "write-probe", "platform",
                             "worker-init", "worker-io", "worker-format")):
        raise RuntimeError("probe-" + reply[1])
    if type(reply) is not list or len(reply) != 2 or code != 0 or reply[0] != order[0]:
        raise RuntimeError("worker-blocked")
    if order[0] in ("CALC1", "CALC2"):
        limit = 100 ** ((len(order[1]) + 1) // 2)
        values = reply[1]
        if (type(values) is not list or len(values) != len(order[2])
                or not all(chain.integer(x) and abs(x) <= limit for x in values)):
            raise RuntimeError("worker-blocked")
    elif order[0] == "STOCK1":
        values = reply[1]
        if (type(values) is not list or len(values) != len(order[2])
                or not all(chain.integer(x) and x >= -1 for x in values)):
            raise RuntimeError("worker-blocked")
    elif not chain.integer(reply[1]):
        raise RuntimeError("worker-blocked")
    return reply[1]


def main(args):
    try:
        if args == ["--falcon"] and sys.platform == "win32":
            from portable import falcon
            return falcon.main()
        if args == ["--check"]:
            for raw, expected in ((b'["INT1",7,[["MULTIPLY",3],["ADD",5]]]', 26),
                                  (b'["INT1",2147483647,[["ADD",1],["CLAMP",-9,9]]]', -9)):
                if execute(raw) != expected:
                    raise RuntimeError("control")
            if execute(b'["STOCK1",9,[-11,8,-17,-1,7]]') != [-1, 17, 0, -1, 7]:
                raise RuntimeError("stock-control")
            if execute(b'["CALC2","aa*b*c+d-",[[4,3,7,5],[-3,2,6,9]]]') != [50, 15]:
                raise RuntimeError("repeat-control")
            print("READY INT1", sys.platform, platform.release(), platform.version())
        elif args == ["--run"]:
            raw = sys.stdin.buffer.read(1025)
            result = execute(raw)
            if type(result) is list:
                print(chain.decode(raw)[0], *result)
            else:
                print("INT1", result)
        else:
            raise ValueError("mode")
        return 0
    except (OSError, ValueError, ImportError, RuntimeError, RecursionError, subprocess.SubprocessError) as exc:
        # Only diagnostics of the fixed environment. No order or host paths in the output.
        reason = str(exc) if type(exc) is RuntimeError else type(exc).__name__
        from traceback import extract_tb
        where = " > ".join(f"{frame.name}:{frame.lineno}" for frame in extract_tb(exc.__traceback__)[-5:])
        print("BLOCKED INT1", reason[:80], getattr(exc, "winerror", None) or "", where, file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
