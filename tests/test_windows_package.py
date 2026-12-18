"""Offline portable build tests. No Windows installation or real model needed."""

import hashlib
import importlib.util
import json
import subprocess
import zipfile
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "scripts/build_windows_portable.py"
pytestmark = pytest.mark.skipif(not SCRIPT.exists(), reason="needs Windows build tool")


@pytest.fixture(scope="module")
def pack():
    spec = importlib.util.spec_from_file_location("build_windows_portable", SCRIPT)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_packaged_files(pack):
    for name in (
        "win32/win32api.pyd",
        "pywin32_system32/pythoncom313.dll",
        "_sounddevice_data/portaudio-binaries/libportaudio64bit.dll",
        "jsonschema_specifications/schemas/draft201909/vocabularies/core",
        "pkg.dist-info/licenses/LICENSE.BSD",
        "certifi/cacert.pem",
    ):
        assert pack.wheel_file(Path(name)), name


def test_excluded_files(pack):
    for name in (
        "../../Scripts/freefall.exe",
        "outside/../credentials.json",
        "/tmp/secret.json",
        "pkg/.env",
        "__editable__.freefall-0.2.0.pth",
        "pkg.dist-info/direct_url.json",
        "pkg.dist-info/uv_cache.json",
        "_sounddevice_data/portaudio-binaries/libportaudioarm64.dll",
        "win32/test/admin.py",
        "__pycache__/foo.pyc",
    ):
        assert not pack.wheel_file(Path(name)), name


def test_copy_app_only_collects_app_files(pack, tmp_path, monkeypatch):
    monkeypatch.setattr(pack, "ROOT", tmp_path)
    files = (
        pack.CLIENT,
        "Freefall.cmd",
        "LICENSE",
        "src/freefall/tested_models.json",
        "src/freefall/update_keys.json",
        "src/freefall/live/agent.py",
    )
    for name in (
        *files,
        ".env",
        "src/freefall/config.toml",
        "src/freefall/keys.json",
        "src/freefall/__pycache__/a.pyc",
    ):
        src = tmp_path / name
        src.parent.mkdir(parents=True, exist_ok=True)
        src.write_bytes(b"data")
    dst = tmp_path / "output"
    pack.copy_app(dst)
    assert {path.relative_to(dst) for path in dst.rglob("*") if path.is_file()} == {Path(name) for name in files}


@pytest.fixture
def model(pack, tmp_path, monkeypatch):
    archive = tmp_path / pack.ARCHIVE
    with zipfile.ZipFile(archive, "w") as bundle:
        for name in ("llama-server.exe", "llama-server-impl.dll", "ggml.dll", "LICENSE-LLVM", "llama-bench.exe"):
            bundle.writestr(name, b"stub")
    monkeypatch.setattr(pack, "ARCHIVE_SHA256", hashlib.sha256(archive.read_bytes()).hexdigest())
    monkeypatch.setattr(pack, "MODELS", {"model.gguf": hashlib.sha256(b"gguf").hexdigest()})
    (tmp_path / "model.gguf").write_bytes(b"gguf")
    return tmp_path


def test_verified_model_package(pack, model):
    dst = model / "output"
    (model / "models.json").write_text("untrusted")
    (model / "secret.txt").write_text("unrelated")
    pack.copy_models(model, dst)
    assert {p.name for p in dst.iterdir()} == {"model.gguf", "models.json", "vulkan"}
    assert json.loads((dst / "models.json").read_text()) == [
        {"Name": "model.gguf", "Size": 4, "Sha256": pack.MODELS["model.gguf"]}
    ]
    assert {p.name for p in (dst / "vulkan").iterdir()} == {
        "llama-server.exe",
        "llama-server-impl.dll",
        "ggml.dll",
        "LICENSE-LLVM",
    }


@pytest.mark.parametrize("bad_archive", [False, True])
def test_mismatched_hash_rejected(pack, model, bad_archive):
    path = model / (pack.ARCHIVE if bad_archive else "model.gguf")
    path.write_bytes(b"wrong")
    with pytest.raises(ValueError, match="SHA-256 mismatch"):
        pack.copy_models(model, model / "output")


def test_client_check_only_accepts_expected_usage(pack, monkeypatch):
    result = subprocess.CompletedProcess([], 2, stdout=b"", stderr=b"usage: --fake [--private NAME]")

    def fake_run(args, **kwargs):
        assert args[1:] == ["--fake", "--help"]
        return result

    monkeypatch.setattr(pack.subprocess, "run", fake_run)
    pack.check_client(pack.CLIENT)
    result.stderr = b"DLL missing"
    with pytest.raises(RuntimeError):
        pack.check_client(pack.CLIENT)
