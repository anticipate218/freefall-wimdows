"""Lazy, single-user llama.cpp service for the Windows panel."""

from __future__ import annotations

import atexit
import os
import secrets
import socket
import subprocess
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path

import httpx

from .config import Config

ROOT = Path(__file__).resolve().parents[2]
WEIGHTS = ROOT / ".scratch" / "win-review" / "model"
MODEL = "Qwen3VL-2B-Instruct-Q4_K_M.gguf"
PROJECTOR = "mmproj-Qwen3VL-2B-Instruct-Q8_0.gguf"
ALIAS = "qwen3-vl-2b-instruct"


@dataclass
class LocalConfig(Config):
    """Do not inherit a cloud gateway's URL or key for a local request."""

    endpoint: str = ""
    local_key: str = field(default="", repr=False)

    def base_url_unchecked(self, vendor):
        return self.endpoint if vendor == "openai-compatible" else super().base_url_unchecked(vendor)

    def api_key(self, vendor):
        return self.local_key if vendor == "openai-compatible" else None

    def public_dict(self):
        data = super().public_dict()
        data.pop("local_key", None)
        return data


class LocalServer:
    def __init__(self, folder: Path = WEIGHTS):
        self.folder = folder
        self._lock = threading.Lock()
        self._child: subprocess.Popen | None = None
        self._url = ""
        self._key = ""

    def _stop(self):
        child, self._child = self._child, None
        self._url = self._key = ""
        if child and child.poll() is None:
            child.terminate()
            try:
                child.wait(timeout=3)
            except subprocess.TimeoutExpired:
                child.kill()
                child.wait(timeout=3)

    def close(self):
        with self._lock:
            self._stop()

    def _start(self, cancel, progress, gpu):
        binary = self.folder / "vulkan" / "llama-server.exe"
        if not all(f.is_file() for f in (binary, self.folder / MODEL, self.folder / PROJECTOR)):
            raise FileNotFoundError("找不到本机模型。请在安装目录运行 Install.cmd --model，或选择已配置的云端服务。")
        with socket.socket() as sock:
            sock.bind(("127.0.0.1", 0))
            port = sock.getsockname()[1]
        self._key = secrets.token_urlsafe(32)
        self._url = f"http://127.0.0.1:{port}/v1"
        env = {
            k: os.environ[k]
            for k in ("SystemRoot", "WINDIR", "LOCALAPPDATA", "USERPROFILE", "TMP", "TEMP")
            if k in os.environ
        }
        env["LLAMA_API_KEY"] = self._key
        args = [
            str(binary),
            "--host",
            "127.0.0.1",
            "--port",
            str(port),
            "--offline",
            "--no-ui",
            "--no-slots",
            "--log-disable",
            "--parallel",
            "1",
            "--alias",
            ALIAS,
            "-m",
            MODEL,
            "--mmproj",
            PROJECTOR,
            "-c",
            "8192",
            "-t",
            str(min(8, os.cpu_count() or 4)),
            "-ngl",
            "auto" if gpu else "0",
        ]
        if not gpu:
            args.extend(["--device", "none", "--no-mmproj-offload"])
        progress("正在加载本机视觉模型…" if gpu else "正在切换到 CPU 推理…")
        self._child = subprocess.Popen(
            args,
            cwd=self.folder,
            env=env,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
        deadline = time.monotonic() + 65
        with httpx.Client(trust_env=False, timeout=1.0) as client:
            while time.monotonic() < deadline:
                if cancel.wait(0.12):
                    raise InterruptedError("已取消。")
                if self._child.poll() is not None:
                    return False
                try:
                    r = client.get(self._url + "/models", headers={"Authorization": "Bearer " + self._key})
                    if r.status_code == 200 and any(x["id"] == ALIAS for x in r.json()["data"]):
                        return True
                except (httpx.HTTPError, KeyError, ValueError, TypeError):
                    continue
        return False

    def config(self, cancel, progress) -> Config:
        with self._lock:
            if cancel.is_set():
                raise InterruptedError("已取消。")
            if self._child is None or self._child.poll() is not None:
                self._stop()
                try:
                    for gpu in (True, False):
                        if self._start(cancel, progress, gpu):
                            break
                        self._stop()
                    else:
                        raise RuntimeError("本地推理服务启动失败，请检查可用内存、驱动和模型文件。")
                except BaseException:
                    self._stop()
                    raise
            return LocalConfig(
                provider="openai-compatible:" + ALIAS,
                endpoint=self._url,
                local_key=self._key,
                decider="local",
                stt="fake:unused",
                app_notes=False,
                log_sessions=False,
            )


server = LocalServer()
atexit.register(server.close)
