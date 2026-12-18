"""One private Rust client per Windows panel operation, on a worker thread."""

from __future__ import annotations

import asyncio
import json
import math
import os
import re
import socket
import struct
import subprocess
import sys
import threading
from collections.abc import Callable
from contextlib import suppress
from dataclasses import replace
from io import BytesIO
from pathlib import Path

from PIL import Image
from websockets.asyncio.server import serve

from .config import Config
from .providers._http import aclose_all
from .redact import redact_provider_text
from .server import Hub, ws_logger
from .server.dispatch import recoverable
from .types import Frame

_Progress = Callable[[str], None]
_CLIENT = Path(__file__).resolve().parents[2] / "clients" / "target" / "release" / "freefall-windows.exe"
_NO_FRAME = "没有收到应用画面。请确认应用已打开、窗口可见且未最小化。"
_CHANGED = "目标应用实例已变化。请重新预览并确认要操作的应用。"
_INSTANCE = re.compile(r"[1-9][0-9]{0,9}:[1-9][0-9]{0,19}")
_PLACEHOLDER = "panel-request"
_CLIENT_EVENTS = {
    "media.frame.meta",
    "ax.elements",
    "ax.result",
    "client.state",
    "input.text.append",
    "computer.command.results",
    "confirm.reply",
    "computer.input.nack",
}


def _target(value: str) -> str:
    name = value.strip()
    if name.lower().endswith(".exe"):
        name = name[:-4]
    if not re.fullmatch(r"\w[\w .+()\-]{0,250}", name) or name.lower().endswith((" ", ".", ".exe")):
        raise ValueError("请输入单个应用的进程名，例如 notepad 或 notepad.exe。")
    if name.lower() == "windowsterminal":
        raise ValueError("Windows Terminal 的多个标签页可能属于不同程序，无法单独共享。")
    return name


def _owns_connection(pid: int, peer: tuple, local: tuple) -> bool:
    """Match this connection's client end to our child before accepting a session.

    The native CLI has no owner-token option. A loopback port on its own
    would allow another local process to use the panel's provider.
    """
    import ctypes

    table = ctypes.WinDLL("iphlpapi").GetExtendedTcpTable
    size = ctypes.c_ulong()
    for _ in range(3):
        buf = ctypes.create_string_buffer(size.value)
        # TCP_TABLE_OWNER_PID_CONNECTIONS, IPv4. The table may grow between calls.
        status = table(buf, ctypes.byref(size), False, socket.AF_INET, 4, 0)
        if status == 122:  # ERROR_INSUFFICIENT_BUFFER
            continue
        if status:
            return False
        count = struct.unpack_from("<I", buf)[0]
        row = struct.Struct("<I4sI4sII")  # MIB_TCPROW_OWNER_PID
        for i in range(count):
            state, src, sport, dst, dport, owner = row.unpack_from(buf, 4 + i * row.size)
            if state == 5 and owner == pid and (src, dst) == (socket.inet_aton(peer[0]), socket.inet_aton(local[0])):
                if (sport, dport) == (socket.htons(peer[1]), socket.htons(local[1])):
                    return True
        return False
    return False


def _receipt(session) -> str:
    # Session.acted contains acknowledged mutations only. Never echo the
    # stored command text, which may include personal information.
    actions = [verb for _, verb, _ in session.acted]
    if not actions:
        return "没有收到操作回执。请重新预览核对结果。"
    labels = {"el_type": "填写控件", "el_press": "按下控件", "type": "输入", "press": "按键", "click": "点击"}
    recent = " → ".join(labels.get(v, v) for v in actions[-6:])
    prefix = "最近 6 步" if len(actions) > 6 else f"{len(actions)} 步"
    return f"Windows 客户端已确认{prefix}操作　{recent}\n请重新预览核对结果。"


class _PanelSocket:
    """Adapt the CLI's one-shot protocol to a single panel request.

    Keep the prompt out of the process command line. Only substitute it once,
    after Hub validated the private frame. Inspect protocol events rather than
    parsing CLI output, which includes arbitrary, possibly multiline model text.
    """

    def __init__(self, ws, hub: Hub, target: str, prompt: str | None, cancel: threading.Event, progress: _Progress):
        self.ws, self.hub = ws, hub
        self.request = ws.request
        self.close = ws.close
        self.target, self.prompt = target, prompt
        self.mode = "dry-run" if prompt is None else "background"
        self.cancel, self.progress = cancel, progress
        self.frame: Frame | None = None
        self.instance = ""
        self.failure = ""
        self.started = self.done = False
        self.replies: list[str] = []
        self.receipt = ""
        self.in_scope: Callable[[], bool] | None = None

    def check_target(self) -> bool:
        if self.in_scope is None or self.in_scope():
            return True
        self.failure = "前台应用已切换，停止本次任务。"
        return False

    async def recv(self):
        raw = await self.ws.recv()
        data = json.loads(raw)["data"]
        if (
            not isinstance(data, dict)
            or data.get("target_app") != self.target
            or data.get("capture", "app") != "app"
            or data.get("platform") != "windows"
            or data.get("mode") != self.mode
            or set(data.get("modes", [])) != {"dry-run", self.mode}
        ):
            self.failure = "客户端未绑定指定应用或操作模式不匹配，已停止。"
            raise ValueError(self.failure)
        return raw

    async def __aiter__(self):
        session = next(iter(self.hub.sessions))
        async for raw in self.ws:
            if self.cancel.is_set() or self.failure:
                return
            if isinstance(raw, bytes):
                if raw[:1] != b"\x01":
                    self.failure = "仅支持应用画面，已拒绝其他媒体。"
                    return
                yield raw
                continue
            event = json.loads(raw)
            kind, data = event["type"], event["data"]
            if kind not in _CLIENT_EVENTS or not isinstance(data, dict):
                self.failure = "该客户端请求不适用于单应用任务，已停止。"
                return
            if kind == "ax.elements" and self.prompt is None:
                # An image preview needs no accessibility text.
                continue
            if kind == "input.text.append":
                if not self.check_target():
                    return
                if self.prompt is None or self.started or data.get("text") != _PLACEHOLDER:
                    self.failure = "客户端发送了未授权的任务，已停止。"
                    return
                if self.frame is None or self.frame is not session.ring.newest():
                    self.failure = _NO_FRAME
                    return
                self.started = True
                event["data"] = {"text": self.prompt}
                raw = json.dumps(event)
                self.progress("正在处理指定应用的任务…")
                if self.cancel.is_set():
                    return
            elif kind == "computer.command.results":
                for result in data["results"]:
                    if result.get("ok") is True:
                        continue
                    # Only dispatch may replan a known refusal with no input
                    # posted. Never retry unknown or ambiguous failures here.
                    error = result.get("error")
                    if (
                        self.started
                        and result.get("cmd_id") == session.cmd_id
                        and (error == "stale_target" or recoverable(error, self.mode))
                    ):
                        continue
                    self.failure = "应用拒绝了后台操作，请重新预览核对已执行的步骤。"
                    break
            elif kind == "confirm.reply" and data.get("approved") is not True:
                self.failure = "该操作需要额外确认，Windows 客户端已拒绝。"
            elif kind == "computer.input.nack":
                self.failure = "用户已接管，任务停止。"
            yield raw
            if kind == "media.frame.meta":
                frame = session.ring.newest()
                if session.private_capture and frame and frame.seq == data["seq"] and frame.meta.get("region"):
                    self.frame = frame

    async def send(self, raw):
        if isinstance(raw, str):
            event = json.loads(raw)
            kind, data = event["type"], event["data"]
            # A connection check never reads past session.created. Unread
            # server data can make Windows reset TCP on exit, dropping the
            # preview's trailing frame metadata.
            if self.prompt is None and kind == "computer.label.updated":
                return
            if kind == "computer.commands" and (
                not self.started or self.cancel.is_set() or self.failure or not self.check_target()
            ):
                await self.close()
                return
            if kind == "error":
                self.failure = self.failure or "任务未完成。" + redact_provider_text(data["message"])[:300]
            elif kind == "say":
                self.replies.append(data["text"])
            elif kind == "task.updated" and data.get("origin") == "user" and data["state"] == "done":
                self.done = True
                if self.started:
                    self.receipt = _receipt(next(iter(self.hub.sessions)))
                if notes := data.get("notes"):
                    self.replies.append(notes[-1])
        await self.ws.send(raw)


def _args(port: int, name: str, instance: str | None, seconds: int) -> list[str]:
    url = f"ws://127.0.0.1:{port}/v1/session"
    args = [str(_CLIENT), "--panel-instance", instance or "preview", "--brain", url, "--private", name, "--mode"]
    if instance is not None:
        return args + ["background", "--text", _PLACEHOLDER, "--seconds", str(seconds)]
    return args + ["dry-run"]


async def _run(
    name: str,
    prompt: str | None,
    cfg: Config,
    cancel: threading.Event,
    progress: _Progress,
    instance: str | None = None,
    in_scope: Callable[[], bool] | None = None,
) -> _PanelSocket:
    if cancel.is_set():
        raise RuntimeError("已取消。")
    if prompt is not None and (not isinstance(instance, str) or not _INSTANCE.fullmatch(instance)):
        raise ValueError("请先预览目标应用，确认应用实例后再执行。")
    if sys.platform != "win32" or not _CLIENT.is_file():
        raise RuntimeError("未找到 Windows 客户端，请先编译 clients/target/release/freefall-windows.exe。")
    panel: _PanelSocket | None = None
    hub = Hub(cfg)

    async def connect(ws):
        nonlocal panel
        if panel or proc.poll() is not None or not _owns_connection(proc.pid, ws.remote_address, ws.local_address):
            await ws.close(1008, "private panel connection")
            return
        panel = _PanelSocket(ws, hub, name, prompt, cancel, progress)
        panel.in_scope = in_scope
        await hub.websocket(panel)

    progress(f"正在读取 {name} 的应用窗口…")
    seconds = math.ceil(cfg.max_seconds) + 3 if prompt is not None else 0
    try:
        async with serve(
            connect,
            "127.0.0.1",
            0,
            origins=[None],
            max_size=8 << 20,
            open_timeout=3,
            close_timeout=1,
            logger=ws_logger(),
        ) as server:
            args = _args(server.sockets[0].getsockname()[1], name, instance, seconds)
            # Popen binds the child PID before the event loop can accept it.
            # No keys or model configuration are needed by the OS client.
            env = {k: os.environ[k] for k in ("SystemRoot", "TEMP", "TMP", "USERPROFILE") if k in os.environ}
            proc = subprocess.Popen(
                args,
                env=env,
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.PIPE,
                creationflags=subprocess.CREATE_NO_WINDOW,
            )
            result = asyncio.create_task(asyncio.to_thread(proc.communicate))
            try:
                async with asyncio.timeout(seconds + 15):
                    while not result.done():
                        if cancel.is_set():
                            raise RuntimeError("已取消。")
                        if panel and (panel.failure or not panel.check_target()):
                            raise RuntimeError(panel.failure)
                        await asyncio.wait([result], timeout=0.05)
            finally:
                if not result.done():
                    # Disconnect first so Client::drop can release held input.
                    if panel:
                        with suppress(OSError):
                            await panel.close()
                    await asyncio.wait([result], timeout=1)
                    if not result.done():
                        with suppress(ProcessLookupError):
                            proc.kill()
                _, err = await result
    except TimeoutError as exc:
        raise RuntimeError("等待 Windows 客户端超时，已停止。") from exc
    finally:
        await aclose_all()
    if cancel.is_set():
        raise RuntimeError("已取消。")
    if panel and panel.failure:
        raise RuntimeError(panel.failure)
    if proc.returncode:
        if b"panel target changed since preview" in err:
            raise RuntimeError(_CHANGED)
        if b"unknown argument --panel-instance" in err:
            raise RuntimeError("客户端不支持应用实例校验，请更新 Windows 客户端。")
        if b"no visible window" in err:
            raise RuntimeError(_NO_FRAME)
        raise RuntimeError("Windows 客户端已停止，请检查应用窗口和捕获权限。")
    if not panel or not panel.frame:
        raise RuntimeError(_NO_FRAME)
    if prompt is None:
        # The private client emits this line before capture. Its process
        # identity stays in memory and never goes into a model prompt.
        values = [s.removeprefix(b"panel-instance ") for s in err.splitlines() if s.startswith(b"panel-instance ")]
        if len(values) != 1 or not _INSTANCE.fullmatch(values[0].decode("ascii", "replace")):
            raise RuntimeError("无法核实应用实例，请重新预览。")
        panel.instance = values[0].decode("ascii")
    if prompt is not None and not (panel.started and panel.done):
        raise RuntimeError("未收到任务完成回执。请重新预览，核对已执行的步骤。")
    return panel


def capture_app(target: str, cancel: threading.Event, progress: _Progress) -> Image.Image:
    """Get one in-memory private preview. No input or model request."""
    cfg = Config(provider="fake:demo", decider="local", app_notes=False, ring_size=1)
    panel = asyncio.run(_run(_target(target), None, cfg, cancel, progress))
    if panel.frame is None:
        raise RuntimeError(_NO_FRAME)
    with Image.open(BytesIO(panel.frame.jpeg), formats=["JPEG"]) as image:
        preview = image.convert("RGB")
    preview.info["freefall_instance"] = panel.instance
    return preview


def run_background(
    target: str,
    prompt: str,
    cfg: Config,
    cancel: threading.Event,
    progress: _Progress,
    *,
    instance: str | None = None,
    in_scope: Callable[[], bool] | None = None,
) -> str:
    """Run the reviewed request with the normal gate and denied headless confirmations."""
    if not prompt.strip():
        raise ValueError("请先输入任务。")
    cfg = replace(cfg, drive_allowed=False, confirmations=True, log_sessions=False, app_notes=False, pointer="")
    panel = asyncio.run(_run(_target(target), prompt, cfg, cancel, progress, instance, in_scope))
    reply = "\n".join(dict.fromkeys(panel.replies)).strip()
    if reply.lower() in {"", "summary", "done"}:
        return panel.receipt
    return f"{panel.receipt}\n\n模型回复\n{reply}"
