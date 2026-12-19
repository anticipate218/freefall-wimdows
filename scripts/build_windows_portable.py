r"""Build a local, relocatable Windows x64 folder offline.

Run .venv\Scripts\python.exe -X utf8 scripts/build_windows_portable.py ..\Freefall-Windows
from the checkout with [dev,voice] installed, a Rust release client and the pinned
llama.cpp archive and model files under MODEL. Use --crt to select a Visual Studio
x64 redistributable directory. The output must be new. No installer or pip is run.
"""

from __future__ import annotations

import argparse
import hashlib
import importlib
import importlib.metadata
import json
import os
import shutil
import subprocess
import sys
import sysconfig
import tomllib
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
CLIENT = Path("clients/target/release/freefall-windows.exe")
MODEL = Path(".scratch/win-review/model")
ARCHIVE = "llama-b13418-bin-win-vulkan-x64.zip"
ARCHIVE_SHA256 = "a11727d76da7202156f9f06b46a06b043d09c6071465c590301c45f25cb8ea0a"
MODELS = {
    "Qwen3VL-2B-Instruct-Q4_K_M.gguf": "089d75c52f4b7ffc56ba998ffc50aae89fcafc755f9e7208aacca281dca6c2ae",
    "mmproj-Qwen3VL-2B-Instruct-Q8_0.gguf": "f9a68fabba69c3b81e153367b2c7521030b0fa8bb0de400c9599c8e6725f9c82",
}


def check_hash(path: Path, expected: str) -> None:
    with path.open("rb") as stream:
        if hashlib.file_digest(stream, "sha256").hexdigest() != expected:
            raise ValueError(f"SHA-256 mismatch for {path}")


def copy_file(src: Path, dst: Path) -> None:
    dst.parent.mkdir(parents=True, exist_ok=True)
    shutil.copyfile(src, dst)


def copy_models(src: Path, dst: Path) -> None:
    archive = src / ARCHIVE
    check_hash(archive, ARCHIVE_SHA256)
    engine = dst / "vulkan"
    engine.mkdir(parents=True)
    with zipfile.ZipFile(archive) as bundle:
        for name in bundle.namelist():
            if (
                name == "llama-server.exe"
                or name.startswith("LICENSE")
                or (name.endswith(".dll") and (not name.endswith("-impl.dll") or name == "llama-server-impl.dll"))
            ):
                bundle.extract(name, engine)
    for name in ("LICENSE-llama.cpp", "LICENSE-Qwen"):
        if (src / name).is_file():
            copy_file(src / name, dst / name)
    # Regenerate the manifest from pinned names, never from arbitrary download metadata.
    manifest = []
    for name, digest in MODELS.items():
        copy_file(src / name, dst / name)
        check_hash(dst / name, digest)
        manifest.append({"Name": name, "Size": (dst / name).stat().st_size, "Sha256": digest})
    (dst / "models.json").write_text(json.dumps(manifest, indent=2) + "\n", encoding="utf-8")


def wheel_file(path: Path) -> bool:
    """Select installed runtime files, preserving data and distribution licenses."""
    if not path.parts or path.anchor or ".." in path.parts or any(part.startswith(".") for part in path.parts):
        return False
    if path.parts[0].endswith(".dist-info"):
        return "licenses" in path.parts or path.name.startswith(
            ("METADATA", "LICENSE", "COPYING", "NOTICE", "entry_points")
        )
    if set(path.parts) & {"__pycache__", "test", "tests", "demos", "pythonwin", "adodbapi", "isapi", "HTML"}:
        return False
    if path.parts[0] == "_sounddevice_data" and path.suffix == ".dll":
        return "64bit" in path.name
    return path.suffix.lower() in {"", ".py", ".pyd", ".dll", ".json", ".pem", ".txt", ".typed"}


def copy_wheels(dst: Path) -> None:
    from packaging.requirements import Requirement

    project = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))["project"]
    site = Path(sysconfig.get_path("purelib")).resolve()
    for spec in project["dependencies"] + project["optional-dependencies"]["voice"]:
        req = Requirement(spec)
        if req.marker and not req.marker.evaluate():
            continue
        dist = importlib.metadata.distribution(req.name)
        if dist.version not in req.specifier or not dist.files:
            raise ValueError(f"Expected {req}, found {dist.version} or no wheel inventory")
        for entry in dist.files:
            path = Path(entry)
            if not wheel_file(path):
                continue
            src = Path(str(dist.locate_file(entry))).resolve()
            if not src.is_relative_to(site):
                raise ValueError(f"Outside virtual environment: {src}")
            # DLLs beside python.exe work even with import site disabled.
            target = dst / path.name if path.parts[0] == "pywin32_system32" else dst / "packages" / path
            copy_file(src, target)


def copy_runtime(dst: Path) -> None:
    base = Path(sys.base_prefix)
    for name in ("python.exe", "pythonw.exe", "python3.dll", "python313.dll", "LICENSE.txt"):
        copy_file(base / name, dst / name)
    for dll in (base / "DLLs").iterdir():
        if dll.suffix in (".pyd", ".dll") and not dll.stem.endswith("_d") and ".cp313t" not in dll.name:
            if not dll.name.startswith(("_test", "_ctypes_test")):
                copy_file(dll, dst / "DLLs" / dll.name)
    skip = shutil.ignore_patterns(
        "__pycache__",
        "*.pyc",
        "*.pth",
        "site-packages",
        "sitecustomize.py",
        "usercustomize.py",
        "test",
        "tests",
        "idlelib",
        "ensurepip",
        "turtledemo",
        "venv",
        "demos",
    )
    shutil.copytree(base / "Lib", dst / "Lib", ignore=skip)
    for name in ("tcl8", "tcl8.6", "tk8.6"):
        shutil.copytree(base / "tcl" / name, dst / "tcl" / name, ignore=skip)
    copy_wheels(dst)
    (dst / "python313._pth").write_text(
        "Lib\nDLLs\npackages\npackages/win32\npackages/win32/lib\n../src\n", encoding="ascii"
    )
    copy_file(Path(__file__), dst / "verify.py")


def find_crt() -> Path:
    vs = Path(os.environ.get("ProgramFiles(x86)", "")) / "Microsoft Visual Studio"
    candidates = sorted(vs.glob("*/*/VC/Redist/MSVC/*/x64/Microsoft.VC*.CRT"))
    if not candidates:
        raise FileNotFoundError("Supply the Microsoft Visual C++ x64 redistributable with --crt")
    return candidates[-1]


def copy_app(dst: Path) -> None:
    for name in (CLIENT, "LICENSE", "Freefall.cmd"):
        copy_file(ROOT / name, dst / name)
    for path in (ROOT / "windows-notices").rglob("*"):
        if path.is_file() and not path.is_symlink():
            copy_file(path, dst / path.relative_to(ROOT))
    for source_name, output_name in (("WINDOWS.md", "使用说明.md"), ("WINDOWS-TESTS.md", "测试报告.md")):
        if (ROOT / source_name).is_file():
            copy_file(ROOT / source_name, dst / output_name)
    source = ROOT / "src/freefall"
    for path in source.rglob("*.py"):
        if "__pycache__" not in path.parts and not path.is_symlink():
            copy_file(path, dst / path.relative_to(ROOT))
    for name in ("tested_models.json", "update_keys.json"):
        copy_file(source / name, dst / "src/freefall" / name)


def check_client(exe: Path) -> None:
    # The Rust argument parser currently returns 2 and usage on --help. Use
    # --fake as well so a future parser cannot fall through to real capture.
    result = subprocess.run([exe, "--fake", "--help"], capture_output=True, timeout=10)
    output = (result.stdout + result.stderr).lower()
    if result.returncode not in (0, 2) or b"usage:" not in output or b"--private" not in output:
        raise RuntimeError(f"Windows client usage check failed (exit {result.returncode})")


def verify(root: Path) -> None:
    """Exercise the portable runtime without opening a window, recording or requesting inference."""
    if not sys.flags.isolated or any(not Path(path).resolve().is_relative_to(root) for path in sys.path):
        raise RuntimeError("Python paths are not isolated to the portable folder")
    for name in (
        "tkinter",
        "PIL.ImageTk",
        "sounddevice",
        "pythoncom",
        "win32api",
        "win32com.client",
        "win32com.server.util",
        "mcp",
        "freefall.win_bridge",
        "freefall.win_float",
        "freefall.win_avatar",
        "freefall.win_docx",
        "freefall.win_write",
        "win32com.shell.shell",
        "freefall.win_voice",
        "freefall.win_profiles",
        "freefall.win_setup",
        "freefall.win_ccswitch",
        "freefall.win_vault",
        "win32crypt",
        "win32cryptcon",
        "freefall.win_sort",
        "freefall.win_system",
        "freefall.win_tasks",
        "freefall.win_flow",
        "freefall.win_workflow",
        "freefall.win_exports",
        "freefall.win_viewer",
        "freefall.win_listen",
        "freefall.win_say",
        "freefall.win_targets",
        "win32gui",
        "win32process",
        "win32event",
        "freefall.win_panel",
        "freefall.win_speech",
        "freefall.win_local",
        "freefall.win_assistant",
    ):
        importlib.import_module(name)
    import tkinter

    tcl = Path(tkinter.Tcl().eval("info library")).resolve()
    if not tcl.is_relative_to(root):
        raise RuntimeError(f"Tcl loaded from outside portable folder: {tcl}")
    check_client(root / CLIENT)
    for name, digest in MODELS.items():
        check_hash(root / MODEL / name, digest)
    for args in (
        [sys.executable, "-I", "-B", "-X", "utf8", "-m", "freefall", "--help"],
        [str(root / MODEL / "vulkan/llama-server.exe"), "--version"],
    ):
        subprocess.run(args, check=True, timeout=30, capture_output=True)
    print(
        "Freefall portable OK. Isolated Python, Tcl, panel, voice, CLI, Windows client, model runtime and model hashes."
    )


def build(dst: Path, crt: Path) -> None:
    if sysconfig.get_platform() != "win-amd64" or sys.version_info[:2] != (3, 13) or sys.prefix == sys.base_prefix:
        raise RuntimeError("Run inside the project's Windows x64 CPython 3.13 virtual environment")
    dst.mkdir(parents=True, exist_ok=False)
    copy_app(dst)
    copy_runtime(dst / "runtime")
    copy_models(ROOT / MODEL, dst / MODEL)
    for folder in (dst / "runtime", dst / CLIENT.parent, dst / MODEL / "vulkan"):
        for dll in ("vcruntime140.dll", "vcruntime140_1.dll", "msvcp140.dll"):
            copy_file(crt / dll, folder / dll)
    subprocess.run([str(dst / "Freefall.cmd"), "--check"], cwd=dst, check=True)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("output", type=Path, nargs="?")
    parser.add_argument("--crt", type=Path)
    parser.add_argument("--verify", action="store_true")
    args = parser.parse_args()
    if args.verify:
        verify(ROOT)
    elif args.output:
        build(args.output.resolve(), args.crt or find_crt())
    else:
        parser.error("supply a new output directory")
