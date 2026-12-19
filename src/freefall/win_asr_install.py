"""Install and verify optional, local SenseVoiceSmall weights for the Windows assistant.

Alibaba FunASR team, ONNX INT8 conversion by csukuangfj for sherpa-onnx.
See https://github.com/modelscope/FunASR/blob/main/MODEL_LICENSE .
No weights are distributed with Freefall. Loading this module never accesses the network.
"""

from __future__ import annotations

import argparse
import hashlib
import importlib.util
import tempfile
import threading
from concurrent.futures import ThreadPoolExecutor, as_completed
from functools import lru_cache
from pathlib import Path

import httpx

ROOT = Path(__file__).resolve().parents[2]
DIRECTORY = ROOT / ".scratch" / "win-review" / "asr"
MODEL = DIRECTORY / "model.int8.onnx"
TOKENS = DIRECTORY / "tokens.txt"
_FILES = {
    TOKENS.name: (315894, "f449eb28dc567533d7fa59be34e2abca8784f771850c78a47fb731a31429a1dc"),
    MODEL.name: (239233841, "c71f0ce00bec95b07744e116345e33d8cbbe08cef896382cf907bf4b51a2cd51"),
}
_REPO = "csukuangfj/sherpa-onnx-sense-voice-zh-en-ja-ko-yue-2024-07-17"
_REVISION = "2365baeacb507f821a0c8120fcee3d484dba7a07"
_SOURCES = ("https://huggingface.co", "https://hf-mirror.com")
_CHUNK = 2 * 1024 * 1024


@lru_cache(maxsize=8)
def _digest(path: Path, mtime: int, inode: int) -> str:
    # Avoid re-reading 239 MB every time the user starts listening.
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def _valid(path: Path, size: int, expected: str) -> bool:
    try:
        meta = path.stat()
        return meta.st_size == size and _digest(path, meta.st_mtime_ns, meta.st_ino) == expected
    except OSError:
        return False


def verified(directory: Path | None = None) -> bool:
    """Verify the model and vocabulary before passing either to the native engine."""
    directory = DIRECTORY if directory is None else directory
    return all(_valid(directory / name, *spec) for name, spec in _FILES.items())


def available() -> bool:
    """No microphone, network or native runtime initialization during discovery."""
    return all(importlib.util.find_spec(name) for name in ("sherpa_onnx", "numpy", "sounddevice")) and verified()


def _check(cancel):
    if cancel.is_set():
        raise InterruptedError("已取消下载语音模型。")


def _read(client, url, start, end, size, cancel):
    """Fetch an exact range. Signed CDN redirect URLs never reach the UI."""
    headers = {"Accept-Encoding": "identity"}
    if end - start != size:
        headers["Range"] = f"bytes={start}-{end - 1}"
    request = client.build_request("GET", url, headers=headers)
    for _ in range(6):
        _check(cancel)
        if request.url.scheme != "https":
            raise ValueError("语音模型只允许通过 HTTPS 下载。")
        response = client.send(request, stream=True, follow_redirects=False)
        try:
            if response.next_request is not None:
                request = response.next_request
                continue
            response.raise_for_status()
            if "Range" in headers and (
                response.status_code != 206
                or response.headers.get("Content-Range") != f"bytes {start}-{end - 1}/{size}"
            ):
                raise ValueError("语音模型分段下载响应无效。")
            data = bytearray()
            for block in response.iter_bytes(65536):
                _check(cancel)
                if len(data) + len(block) > end - start:
                    raise ValueError("语音模型下载长度异常。")
                data.extend(block)
            if len(data) != end - start:
                raise ValueError("语音模型下载不完整。")
            return data
        finally:
            response.close()
    raise ValueError("语音模型下载重定向次数过多。")


def _download(client, source, dest, size, digest, cancel, progress):
    url = f"{source}/{_REPO}/resolve/{_REVISION}/{dest.name}"
    failed = threading.Event()

    def part(start):
        for _ in range(3):
            _check(cancel)
            if failed.is_set():
                raise InterruptedError
            try:
                return _read(client, url, start, min(start + _CHUNK, size), size, cancel)
            except (httpx.TimeoutException, httpx.NetworkError, httpx.RemoteProtocolError):
                continue
        raise ValueError("语音模型下载超时。")

    # Fail fast on an unavailable source before dispatching parallel range requests.
    first = _read(client, url, 0, min(_CHUNK, size), size, cancel)
    with tempfile.TemporaryDirectory(dir=dest.parent) as tmp:
        stage = Path(tmp) / dest.name
        with stage.open("wb") as stream, ThreadPoolExecutor(max_workers=6) as pool:
            stream.write(first)
            received = len(first)
            try:
                pending = {pool.submit(part, i): i for i in range(_CHUNK, size, _CHUNK)}
                for future in as_completed(pending):
                    _check(cancel)
                    stream.seek(pending.pop(future))
                    received += stream.write(future.result())
                    progress(f"正在下载 SenseVoiceSmall · {received * 100 // size}%")
            finally:
                failed.set()
        _check(cancel)
        if not _valid(stage, size, digest):
            raise ValueError("语音模型 SHA-256 校验失败。")
        _check(cancel)
        stage.replace(dest)


def install(cancel=None, progress=print) -> None:
    """Download weights only. The Windows installer pins and installs the engine wheels."""
    cancel = cancel or threading.Event()
    _check(cancel)
    DIRECTORY.mkdir(parents=True, exist_ok=True)
    progress("SenseVoiceSmall · 阿里巴巴 FunASR · sherpa-onnx / csukuangfj INT8")
    if verified():
        progress("SenseVoiceSmall 模型和词表已校验。")
        return
    # Prefer a reachable source for the second file. Never contact a mirror when cached.
    sources = list(_SOURCES)
    with httpx.Client(timeout=httpx.Timeout(25, connect=6)) as client:
        for name, (size, digest) in _FILES.items():
            _check(cancel)
            dest = DIRECTORY / name
            if _valid(dest, size, digest):
                continue
            for source in sources:
                progress(f"正在从 {source} 下载 {name}")
                try:
                    _download(client, source, dest, size, digest, cancel, progress)
                except (httpx.HTTPError, ValueError):
                    continue
                sources = [source, *(s for s in sources if s != source)]
                break
            else:
                raise RuntimeError("语音模型下载或校验失败。请检查网络后重试。") from None
    progress("SenseVoiceSmall 模型和词表已校验。")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--check", action="store_true", help="verify only, no downloads")
    if not parser.parse_args().check:
        try:
            install()
        except (OSError, RuntimeError) as exc:
            raise SystemExit(str(exc)) from None
    if not available():
        raise SystemExit("本机增强语音未安装完整，请重新运行 Install.cmd --asr。")
    print("SenseVoiceSmall OK")


if __name__ == "__main__":
    main()
