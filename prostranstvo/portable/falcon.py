"""One fixed offline probe. The host hashes a read-only handle but never loads GGUF or llama.cpp."""
from contextlib import contextmanager
import hashlib
import json
import os
from pathlib import Path, PureWindowsPath
import re
import sys
import time

LIMIT = 3800
ERRORS = {"CARD", "DRIVER", "HEAT", "TIME", "FILE", "ENGINE", "GPU", "LOAD", "DECODE", "PLACEMENT"}


def parse(raw):
    if not 0 < len(raw) <= LIMIT:
        raise ValueError("size")
    data = json.loads(raw.decode("utf-8"))
    if type(data) is not list or len(data) != 4 or data[0] != "FALCON1":
        raise ValueError("order")
    _, name, size, digest = data
    path = PureWindowsPath(name)
    if (not path.is_absolute() or not re.fullmatch("[a-zA-Z]:", path.drive)
            or str(path) != name or ".." in path.parts or ":" in name[2:]
            or path.suffix.lower() != ".gguf" or any(ord(s) < 32 for s in name)
            or type(size) is not int or not 24 <= size <= 10 << 30
            or not isinstance(digest, str) or not re.fullmatch("[0-9a-f]{64}", digest)):
        raise ValueError("weights")
    return name, size, digest


def transfer(src, expected, check, out=None):
    checksum = hashlib.sha256()
    while block := src.read(4 << 20):
        check()
        if out is not None:
            out.write(block)
        checksum.update(block)
    if checksum.hexdigest() != expected:
        raise RuntimeError("FILE")


@contextmanager
def locked(name, size, digest, check):
    import ctypes as c
    import msvcrt
    import stat
    from portable.isolated_win import api, K, w, DWORD, PTR, HANDLE, close
    path = Path(name)
    drive = api(K, "GetDriveTypeW", w.UINT, w.LPCWSTR)
    if drive(path.anchor) not in (2, 3):
        raise RuntimeError("FILE")
    for part in [*reversed(path.parents), path]:
        if part.lstat().st_file_attributes & stat.FILE_ATTRIBUTE_REPARSE_POINT:
            raise RuntimeError("FILE")
    create = api(K, "CreateFileW", HANDLE, w.LPCWSTR, DWORD, DWORD, PTR, DWORD, DWORD, HANDLE)
    # GENERIC_READ, share only reads, OPEN_EXISTING, OPEN_REPARSE_POINT.
    handle = create(name, 0x80000000, 1, None, 3, 0x200000, None)
    if handle == PTR(-1).value:
        raise RuntimeError("FILE")
    try:
        final = api(K, "GetFinalPathNameByHandleW", DWORD, HANDLE, w.LPWSTR, DWORD, DWORD)
        buf = c.create_unicode_buffer(4096)
        if not 0 < final(handle, buf, len(buf), 0) < len(buf) or buf.value != "\\\\?\\" + name:
            raise RuntimeError("FILE")
        fd = msvcrt.open_osfhandle(handle, os.O_RDONLY | os.O_BINARY)
    except BaseException:
        close(handle)
        raise
    with os.fdopen(fd, "rb", buffering=0) as src:
        status = os.fstat(fd)
        if not stat.S_ISREG(status.st_mode) or status.st_size != size or src.read(4) != b"GGUF":
            raise RuntimeError("FILE")
        src.seek(0)
        transfer(src, digest, check)
        src.seek(0)
        yield handle


class Trial:
    def __init__(self, handle, uuid, check):
        self.handle, self.uuid, self.check = handle, uuid, check

    def stage(self, folder):
        here = Path(__file__).resolve().parent
        for line in (here / "engine.sha256").read_text("ascii").splitlines():
            digest, name = line.split("  ")
            if not re.fullmatch(r"[a-zA-Z0-9_-]+\.dll", name):
                raise RuntimeError("ENGINE")
            with (here.parent / "engine" / name).open("rb") as src, (folder / name).open("xb") as dst:
                transfer(src, digest, self.check, dst)


def response(code, out):
    if len(out) > 256:
        raise RuntimeError("ISOLATION")
    if code == 0 and re.fullmatch(rb"FALCON1 RTX3060 [1-8]\r?\n", out):
        return out.decode("ascii").strip()
    if code == 2 and out.strip() in (b"ENGINE", b"GPU", b"LOAD", b"DECODE", b"PLACEMENT"):
        raise RuntimeError(out.decode("ascii").strip())
    raise RuntimeError("ISOLATION")


def run(raw):
    from portable.accelerator import device
    from portable.isolated_win import windows
    request = parse(raw)
    deadline = time.monotonic() + 120
    with device() as (uuid, monitor):
        def check():
            if time.monotonic() >= deadline:
                raise RuntimeError("TIME")
            monitor()

        with locked(*request, check) as handle:
            check()
            code, out = windows(b"FALCON1", Trial(handle, uuid, check))
            check()
            return response(code, out)


def main():
    try:
        print(run(sys.stdin.buffer.read(LIMIT + 1)), flush=True)
        return 0
    except Exception as exc:
        reason = str(exc) if type(exc) is RuntimeError and str(exc) in ERRORS else "ISOLATION"
        print("BLOCKED", reason, flush=True)
        return 2
