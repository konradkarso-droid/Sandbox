"""Assemble a private, fixed runtime for Windows x64, at build time only."""
from pathlib import Path
import hashlib
import shutil
import subprocess
import sys
import tempfile
import zipfile

URL = "https://www.python.org/ftp/python/3.14.11/python-3.14.11-embed-amd64.zip"
SHA256 = "52b9775fe08eb7344068fb2ea161482cd78fdccbbe921603271cd60aaaec5964"
HERE = Path(__file__).resolve().parent
MODULES = ("__init__.py", "chain.py", "broker.py", "worker.py", "isolated_win.py", "accelerator.py", "falcon.py")


def assemble(target, source=None, engine=None):
    target = target.resolve()
    target.parent.mkdir(parents=True, exist_ok=True)
    if target.exists():
        raise FileExistsError(target)
    with tempfile.TemporaryDirectory(dir=target.parent) as tmp:
        if source is None:
            source = Path(tmp) / "python.zip"
            subprocess.run(["curl", "-q", "--proto", "=https", "--proto-redir", "=https", "-fsSL",
                            "--max-time", "180", "--retry", "2", "-o", str(source), URL], check=True)
        if hashlib.sha256(source.read_bytes()).hexdigest() != SHA256:
            raise ValueError("unexpected Python runtime")
        root = Path(tmp) / "image"
        (root / "portable").mkdir(parents=True)
        with zipfile.ZipFile(source) as pkg:
            pkg.extractall(root / "runtime")
        for name in MODULES:
            shutil.copyfile(HERE / name, root / "portable" / name)
        for name in ("NOTICE", "LICENSE"):
            shutil.copyfile(HERE.parents[1] / name, root / name)
        if engine:
            engine(Path(tmp), root / "engine")
            lines = []
            for dll in sorted((root / "engine").glob("*.dll")):
                with dll.open("rb") as stream:
                    digest = hashlib.file_digest(stream, "sha256").hexdigest()
                lines.append(f"{digest}  {dll.name}\n")
            (root / "portable/engine.sha256").write_text("".join(lines), encoding="ascii")
        root.rename(target)


if __name__ == "__main__":
    if sys.argv[2:] == ["--with-falcon"]:
        sys.path.insert(0, str(HERE))
        from build_probe import build
        assemble(Path(sys.argv[1]), engine=build)
    elif len(sys.argv) == 2:
        assemble(Path(sys.argv[1]))
    else:
        raise SystemExit(2)
