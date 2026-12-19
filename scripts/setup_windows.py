"""Set up a local Windows checkout or the Windows release ZIP. No administrator rights."""

from __future__ import annotations

import argparse
import shutil
import subprocess
import sys
import tempfile
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
import build_windows_portable as portable  # noqa: E402

VENV = ROOT / ".venv"
PY = VENV / "Scripts/python.exe"
CLIENT = ROOT / portable.CLIENT
MODEL = ROOT / portable.MODEL
REVISION = "1d49f1a70c0c1ea52f82fd46ea44b388183aa16c"


def command(*args):
    subprocess.run([str(x) for x in args], cwd=ROOT, check=True)


def download(url, dest, digest):
    if dest.is_file():
        portable.check_hash(dest, digest)
        return
    print("Downloading", dest.name, flush=True)
    with tempfile.NamedTemporaryFile(dir=dest.parent, delete=False) as stream:
        temp = Path(stream.name)
        try:
            with urllib.request.urlopen(url, timeout=120) as response:
                if not response.geturl().startswith("https://"):
                    raise ValueError("Expected an HTTPS download")
                shutil.copyfileobj(response, stream, 1024 * 1024)
            stream.close()
            portable.check_hash(temp, digest)
            temp.rename(dest)
        finally:
            stream.close()
            temp.unlink(missing_ok=True)


def models():
    if MODEL.exists():
        check_model()
        return
    MODEL.parent.mkdir(parents=True, exist_ok=True)
    cache = MODEL.parent / "downloads"
    cache.mkdir(exist_ok=True)
    download(
        "https://github.com/ggml-org/llama.cpp/releases/download/b13418/" + portable.ARCHIVE,
        cache / portable.ARCHIVE,
        portable.ARCHIVE_SHA256,
    )
    for name, digest in portable.MODELS.items():
        download(
            f"https://modelscope.cn/api/v1/models/Qwen/Qwen3-VL-2B-Instruct-GGUF/repo?Revision={REVISION}&FilePath={name}",
            cache / name,
            digest,
        )
    with tempfile.TemporaryDirectory(dir=MODEL.parent) as tmp:
        stage = Path(tmp) / "model"
        portable.copy_models(cache, stage)
        command(stage / "vulkan/llama-server.exe", "--version")
        stage.rename(MODEL)


def check_model():
    for name, expected in portable.MODELS.items():
        portable.check_hash(MODEL / name, expected)
    command(MODEL / "vulkan/llama-server.exe", "--version")


def check():
    portable.check_client(CLIENT)
    command(
        PY,
        "-I",
        "-B",
        "-X",
        "utf8",
        "-c",
        "import sys, pathlib, tkinter, win32com.client, pythoncom, win32crypt, win32cryptcon, PIL.ImageTk, sounddevice, freefall.win_float as app;"
        "assert pathlib.Path(app.__file__).resolve().parent == pathlib.Path('src/freefall').resolve();"
        "assert sys.prefix != sys.base_prefix; tkinter.Tcl()",
    )
    if MODEL.exists():
        check_model()
    command(
        PY,
        "-I",
        "-B",
        "-X",
        "utf8",
        "-c",
        "from freefall.win_asr_install import available; "
        "print('Speech:', 'SenseVoiceSmall' if available() else 'Windows SAPI (run Install.cmd --asr to upgrade)')",
    )
    print("Freefall Windows OK. Local model:", "installed" if MODEL.exists() else "optional, run Install.cmd --model")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--model", action="store_true", help="also download Qwen3-VL and llama.cpp")
    speech = parser.add_mutually_exclusive_group()
    speech.add_argument("--asr", action="store_true", help="require local SenseVoiceSmall (about 240 MB)")
    speech.add_argument("--basic", action="store_true", help="skip the enhanced speech download and use Windows SAPI")
    parser.add_argument("--check", action="store_true", help="check only, no installation or downloads")
    args = parser.parse_args()
    if (
        sys.platform != "win32"
        or sys.version_info[:2] != (3, 13)
        or sys.maxsize < 2**32
        or sys.implementation.name != "cpython"
    ):
        raise SystemExit("Requires Windows x64 and 64-bit CPython 3.13 with Tcl/Tk.")
    if args.check:
        check()
        if args.asr:
            command(PY, "-I", "-B", "-X", "utf8", "-m", "freefall.win_asr_install", "--check")
        return
    if not CLIENT.exists():
        if not shutil.which("cargo"):
            raise SystemExit("Use the Windows release ZIP, or install Rust MSVC and Visual Studio C++ Build Tools.")
        command(
            "cargo",
            "build",
            "--locked",
            "--release",
            "--manifest-path",
            "clients/Cargo.toml",
            "-p",
            "freefall-windows",
            "--bin",
            "freefall-windows",
        )
    portable.check_client(CLIENT)
    if not PY.exists():
        command(sys.executable, "-I", "-m", "venv", VENV)
    pip = [
        PY,
        "-I",
        "-m",
        "pip",
        "--isolated",
        "--disable-pip-version-check",
        "install",
        "--no-deps",
        "--only-binary=:all:",
        "--require-hashes",
        "--index-url",
        "https://pypi.org/simple",
        "-r",
    ]
    command(*pip, "scripts/voice-windows.txt")
    command(PY, "-I", "-m", "pip", "--isolated", "check")
    site = VENV / "Lib/site-packages"
    (site / "freefall-windows.pth").write_text("../../../src\n", encoding="ascii")
    if not args.basic:
        print("Installing on-device SenseVoiceSmall speech recognition (~240 MB). Use --basic to skip.", flush=True)
        try:
            command(*pip, "scripts/asr-windows.txt")
            command(PY, "-I", "-m", "pip", "--isolated", "check")
            command(PY, "-I", "-B", "-X", "utf8", "-m", "freefall.win_asr_install")
        except subprocess.CalledProcessError:
            if args.asr:
                raise
            print("Enhanced speech unavailable. Windows SAPI remains available. Retry with Install.cmd --asr.")
    if args.model:
        models()
    check()


if __name__ == "__main__":
    try:
        main()
    except (OSError, ValueError, subprocess.CalledProcessError) as exc:
        raise SystemExit(f"Setup failed: {exc}") from None
