"""Build only. Keep the CPU test binary, sample and all download code out of the application."""
from pathlib import Path
import hashlib
import shutil
import subprocess
import tarfile
import zipfile

HERE = Path(__file__).resolve().parent
RELEASE = "https://github.com/ggml-org/llama.cpp/releases/download/b13368/"
HEADERS = ("https://codeload.github.com/ggml-org/llama.cpp/tar.gz/refs/tags/b13368",
           "81e1232e7d10e175aeb1fcde4457c8f560475883c227639f18e7a7d995039f19")
ENGINE = (RELEASE + "llama-b13368-bin-win-cuda-12.4-x64.zip",
          "3295675782a69300436556f588fc56c3bd09200c6c9a259aca1114c0bcd56654")
TEST_ENGINE = (RELEASE + "llama-b13368-bin-win-cpu-x64.zip",
               "6ddc1b22f4d41c191097cb1474e6ccc64d76f006c2b178cb04c61e64cddc103f")
TEST_GGUF = ("https://huggingface.co/ggml-org/models-moved/resolve/499bc8821c6b12b4e53c5bffcb21ec206f212d81/tinyllamas/stories260K.gguf",
             "270cba1bd5109f42d03350f60406024560464db173c0e387d91f0426d3bd256d")
CUBLAS = ("https://files.pythonhosted.org/packages/e2/2a/4f27ca96232e8b5269074a72e03b4e0d43aa68c9b965058b1684d07c6ff8/nvidia_cublas_cu12-12.4.5.8-py3-none-win_amd64.whl",
          "5a796786da89203a0657eda402bcdcec6180254a8ac22d72213abc42069522dc")
CUDA = ("https://files.pythonhosted.org/packages/a8/8b/450e93fab75d85a69b50ea2d5fdd4ff44541e0138db16f9cd90123ef4de4/nvidia_cuda_runtime_cu12-12.4.127-py3-none-win_amd64.whl",
        "09c2e35f48359752dfa822c09918211844a3d93c100a715d79b59591130c5e1e")


def fetch(work, pin):
    url, digest = pin
    file = work / digest
    subprocess.run(["curl", "-q", "--proto", "=https", "--proto-redir", "=https",
                    "-fsSL", "--retry", "2", "--max-time", "180", "-o", str(file), url], check=True)
    with file.open("rb") as stream:
        if hashlib.file_digest(stream, "sha256").hexdigest() != digest:
            raise ValueError("unexpected build input")
    return file


def stage(work, target, stories=False):
    target.mkdir()
    with tarfile.open(fetch(work, HEADERS), "r:gz") as pkg:
        for entry in pkg:
            if not entry.isfile():
                continue
            relative = entry.name.partition("/")[2]
            if relative == "LICENSE":
                file = target / "LICENSE-llama.cpp"
            elif relative.startswith(("include/", "ggml/include/")) and relative.endswith(".h"):
                file = work / "headers" / relative
                file.parent.mkdir(parents=True, exist_ok=True)
            else:
                continue
            with pkg.extractfile(entry) as src, file.open("xb") as out:
                shutil.copyfileobj(src, out)
    files = ["ggml-base.dll", "ggml.dll", "ggml-cpu-x64.dll", "llama.dll", "libomp.dll", "LICENSE-LLVM-OpenMP"]
    if not stories:
        files.append("ggml-cuda.dll")
    with zipfile.ZipFile(fetch(work, TEST_ENGINE if stories else ENGINE)) as pkg:
        for name in files:
            pkg.extract(name, target)
    if not stories:
        for pin, component, dlls in [(CUBLAS, "cublas", ["cublas64_12.dll", "cublasLt64_12.dll"]),
                                     (CUDA, "cuda_runtime", ["cudart64_12.dll"])]:
            with zipfile.ZipFile(fetch(work, pin)) as pkg:
                for name in dlls:
                    with pkg.open(f"nvidia/{component}/bin/{name}") as src, (target / name).open("xb") as out:
                        shutil.copyfileobj(src, out)
                license_file, = (name for name in pkg.namelist() if name.endswith(".dist-info/License.txt"))
                (target / ("LICENSE-" + component)).write_bytes(pkg.read(license_file))


def build(work, target, stories=False):
    stage(work, target, stories)
    directory = work / "build"
    subprocess.run(["cmake", "-S", HERE, "-B", directory, "-A", "x64",
                    f"-DLLAMA={work / 'headers'}", "-DSTORIES_TEST=" + ("ON" if stories else "OFF")], check=True)
    subprocess.run(["cmake", "--build", directory, "--config", "Release", "--target", "probe"], check=True)
    shutil.copyfile(directory / "Release/probe.dll", target / "probe.dll")
