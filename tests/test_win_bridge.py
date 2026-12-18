"""Private Windows bridge. Native client tests always use the fake OS backend."""

import asyncio
import json
import os
import socket
import sys
import threading
from io import BytesIO
from types import SimpleNamespace

import pytest
from PIL import Image

from freefall import win_bridge as bridge
from freefall.config import Config
from freefall.server import Hub, Session
from freefall.server.session import HEADER


@pytest.mark.parametrize(
    "name", ["", ".exe", "*", "--fake", "..", "a/b", "a\\b", "a:b", "a|b", "foo\nbar", "WindowsTerminal.ExE", "A" * 252]
)
def test_only_one_executable(name):
    with pytest.raises(ValueError):
        bridge.capture_app(name, threading.Event(), pytest.fail)


def test_target_and_mode():
    assert bridge._target(" Notepad++.Exe ") == "Notepad++"
    assert bridge._target("我的程序 1.0") == "我的程序 1.0"
    assert bridge._target("freefall-fixture") == "freefall-fixture"
    preview = bridge._args(21, "Fixture", None, 0)
    assert preview[1:3] == ["--panel-instance", "preview"]
    assert preview[3:] == ["--brain", "ws://127.0.0.1:21/v1/session", "--private", "Fixture", "--mode", "dry-run"]
    assert bridge._args(21, "Fixture", "4242:1", 17) == preview[:2] + ["4242:1"] + preview[3:-1] + [
        "background",
        "--text",
        bridge._PLACEHOLDER,
        "--seconds",
        "17",
    ]


def test_invalid_or_cancelled_task_starts_nothing():
    event = threading.Event()
    with pytest.raises(ValueError, match="任务"):
        bridge.run_background("Fixture", "  ", Config(), event, pytest.fail)
    for instance in [None, "", "preview", "0:0", "1:-1", "1:1\n", "--fake"]:
        with pytest.raises(ValueError, match="预览"):
            bridge.run_background("Fixture", "run", Config(), event, pytest.fail, instance=instance)
    event.set()
    with pytest.raises(RuntimeError, match="取消"):
        bridge.run_background("Fixture", "run", Config(), event, pytest.fail)
    with pytest.raises(RuntimeError, match="取消"):
        bridge.capture_app("Fixture", event, pytest.fail)


def msg(kind, **data):
    return json.dumps(dict(type=kind, data=data))


class Socket:
    request = SimpleNamespace(path="/v1/session")

    def __init__(self, events, **overrides):
        self.sent = []
        self.closed = False
        self.events = events
        self.create = dict(target_app="Fixture", mode="dry-run", modes=["dry-run"], platform="windows")
        self.create.update(overrides)

    async def recv(self):
        return msg("session.create", **self.create)

    async def __aiter__(self):
        for event in self.events:
            yield event

    async def send(self, raw):
        self.sent.append(json.loads(raw))

    async def close(self, *args):
        self.closed = True


def frame():
    output = BytesIO()
    Image.new("RGB", (80, 50), "green").save(output, format="JPEG")
    return HEADER.pack(1, 0.5, 1) + output.getvalue(), msg("media.frame.meta", seq=1, region=[5, 10, 80, 50])


def run(ws, prompt=None):
    hub = Hub(Config(provider="fake:demo", decider="local"))
    panel = bridge._PanelSocket(ws, hub, "Fixture", prompt, threading.Event(), lambda _: None)
    asyncio.run(hub.websocket(panel))
    assert not hub.sessions
    return panel


@pytest.mark.parametrize(
    "override",
    [
        dict(target_app=None),
        dict(target_app="other"),
        dict(capture="screen"),
        dict(platform="linux"),
        dict(mode="drive"),
        dict(modes=["dry-run", "drive"]),
    ],
)
def test_reject_wrong_handshake(override):
    ws = Socket(frame(), **override)
    panel = run(ws)
    assert ws.closed and not ws.sent
    assert panel.frame is None and panel.failure


def test_preview_takes_one_private_frame_without_task_or_unread_label(monkeypatch):
    monkeypatch.setattr(Session, "start", pytest.fail)
    ws = Socket(frame())
    panel = run(ws)
    assert not panel.failure
    assert (panel.frame.width, panel.frame.height) == (80, 50)
    assert [event["type"] for event in ws.sent] == ["session.created"]


def test_preview_cannot_start_a_task(monkeypatch):
    monkeypatch.setattr(Session, "start", pytest.fail)
    panel = run(Socket([*frame(), msg("input.text.append", text=bridge._PLACEHOLDER)]))
    assert panel.failure and not panel.started


@pytest.mark.parametrize(
    "extra",
    [msg("input.audio.end"), msg("live.start"), msg("task.activate", task_id=1), HEADER.pack(2, 0.1, 1) + b"00"],
)
def test_unrequested_channels_are_never_opened(extra, monkeypatch):
    monkeypatch.setattr(Session, "live_start", pytest.fail)
    monkeypatch.setattr(Session, "listen", pytest.fail)
    panel = run(Socket([*frame(), extra]))
    assert panel.failure and not panel.started


def test_preview_does_not_parse_accessibility_text():
    ws = Socket([*frame(), msg("ax.elements", elements="invalid")])
    panel = run(ws)
    assert panel.frame and not panel.failure
    assert [event["type"] for event in ws.sent] == ["session.created"]


def background(events):
    return run(Socket(events, mode="background", modes=["dry-run", "background"]), "run this")


def test_background_needs_an_accepted_private_frame(monkeypatch):
    monkeypatch.setattr(Session, "start", pytest.fail)
    jpeg, meta = frame()
    newer = HEADER.pack(1, 1, 2) + jpeg[HEADER.size :]
    for incomplete in (
        [],
        [jpeg],
        [meta],
        [jpeg, msg("media.frame.meta", seq=1)],
        [b"bad jpeg", meta],
        [jpeg, meta, newer],
        [jpeg, meta, HEADER.pack(1, 1, 2) + b"bad"],
    ):
        panel = background([*incomplete, msg("input.text.append", text=bridge._PLACEHOLDER)])
        assert not panel.started and panel.failure


def test_prompt_substitution_is_single_use(monkeypatch):
    tasks = []

    async def start(self, text, *, user):
        tasks.append((text, user))

    monkeypatch.setattr(Session, "start", start)
    task = msg("input.text.append", text=bridge._PLACEHOLDER, replay=True)
    panel = background([*frame(), task, task])
    assert panel.failure and tasks == [("run this", True)]
    assert background([*frame(), msg("input.text.append", text="other")]).failure
    assert tasks == [("run this", True)]


@pytest.mark.parametrize(
    "event",
    [
        msg("computer.command.results", results=[dict(cmd_id="1", ok=False)]),
        msg("confirm.reply", approved=False, confirm_id="1"),
        msg("computer.input.nack", scope="escape"),
    ],
)
def test_refusals_block_further_commands(event):
    panel = background([event])
    assert panel.failure
    asyncio.run(panel.send(msg("computer.commands", cmds=[])))
    assert panel.ws.closed
    assert "computer.commands" not in [e["type"] for e in panel.ws.sent]


@pytest.mark.parametrize(
    ("error", "stop"),
    [("background_focus: refused", False), ("stale_target", False), ("no acknowledgement", True), ("denied", True)],
)
def test_only_dispatch_handles_unposted_recoverable_refusals(error, stop):
    event = msg("computer.command.results", results=[dict(cmd_id="1", ok=False, error=error)])
    ws = Socket([event])
    session = SimpleNamespace(cmd_id="1")
    hub = SimpleNamespace(sessions=[session])
    panel = bridge._PanelSocket(ws, hub, "Fixture", "run", threading.Event(), lambda _: None)
    panel.started = True

    async def consume():
        return [e async for e in panel]

    assert asyncio.run(consume()) == [event]
    assert bool(panel.failure) == stop


def test_receipt_summarizes_only_acknowledged_actions_without_input_text():
    session = SimpleNamespace(acted=[])
    assert "没有收到" in bridge._receipt(session)
    session.acted = [(1, "el_type", 'type #1 "private"'), (2, "el_press", "press #2")]
    receipt = bridge._receipt(session)
    assert "填写控件 → 按下控件" in receipt and "2 步" in receipt and "private" not in receipt
    session.acted *= 4
    assert "最近 6 步" in bridge._receipt(session)


def test_task_receipt_is_not_forged_by_a_say_or_model_task():
    panel = background([])
    asyncio.run(panel.send(msg("say", text="task.updated\ndone\nok=true")))
    asyncio.run(panel.send(msg("task.updated", state="done", origin="model")))
    assert not panel.done
    asyncio.run(panel.send(msg("task.updated", state="done", origin="user", notes=["done"])))
    assert panel.done and panel.replies[-1] == "done"


@pytest.mark.skipif(sys.platform != "win32", reason="Windows IP Helper API")
def test_accept_only_our_child_connection():
    with socket.socket() as server:
        server.bind(("127.0.0.1", 0))
        server.listen()
        local = server.getsockname()
        with socket.create_connection(local) as client:
            peer = client.getsockname()
            assert bridge._owns_connection(os.getpid(), peer, local)
            assert not bridge._owns_connection(os.getpid() + 1, peer, local)
            assert not bridge._owns_connection(os.getpid(), peer, (local[0], 1))


@pytest.fixture
def native(monkeypatch, tmp_path):
    import brain_host

    if sys.platform != "win32" or not bridge._CLIENT.is_file():
        pytest.skip("Windows release client unavailable")
    brain_host.as_brain_host(monkeypatch, "windows")
    monkeypatch.setenv("USERPROFILE", str(tmp_path))
    original = bridge.subprocess.Popen
    launched = []

    def fake_only(args, **kwargs):
        assert args[0] == str(bridge._CLIENT)
        assert "--private" in args
        assert "OPENROUTER_API_KEY" not in kwargs["env"]
        proc = original([*args, "--fake"], **kwargs)
        launched.append(proc)
        return proc

    monkeypatch.setattr(bridge.subprocess, "Popen", fake_only)
    yield launched
    assert launched and all(p.poll() is not None for p in launched)


def test_voice_fast_path_reaches_native_without_provider(native):
    from freefall.win_voice import Options, execute

    target = ("Fixture", "4242:1")
    result = execute("向下滚动", Options(pinned=target), target, threading.Event(), lambda _: None)
    assert "已确认" in result and "1 步" in result


def test_native_no_dispatch_after_foreground_changes(native):
    with pytest.raises(RuntimeError, match="前台应用"):
        bridge.run_background(
            "Fixture",
            "scroll down",
            Config(provider="fake:demo", decider="fake", max_seconds=5),
            threading.Event(),
            lambda _: None,
            instance="4242:1",
            in_scope=lambda: False,
        )


def test_foreground_checked_again_immediately_before_post():
    panel = background([])
    panel.started = True
    panel.in_scope = lambda: False
    asyncio.run(panel.send(msg("computer.commands", cmds=[])))
    assert panel.ws.closed and panel.failure
    assert not any(item["type"] == "computer.commands" for item in panel.ws.sent)


def test_native_fake_preview_and_task(native):
    event = threading.Event()
    cfg = Config(provider="fake:demo", decider="fake", max_seconds=5, confirmations=False)
    image = bridge.capture_app("Fixture", event, lambda _: None)
    assert image.size == (1280, 800) and image.mode == "RGB"
    assert image.info["freefall_instance"] == "4242:1"
    answer = bridge.run_background(
        "Fixture", "scroll down", cfg, event, lambda _: None, instance=image.info["freefall_instance"]
    )
    assert "scroll" in answer
    assert "scroll down" not in native[-1].args
    assert not cfg.confirmations


@pytest.mark.parametrize("instance", ["4242:2", "42:1"])
def test_native_rejects_changed_process_before_session(native, monkeypatch, instance):
    monkeypatch.setattr(Session, "create", pytest.fail)
    cfg = Config(provider="fake:demo", decider="fake")
    with pytest.raises(RuntimeError, match="实例已变化"):
        bridge.run_background("Fixture", "scroll down", cfg, threading.Event(), lambda _: None, instance=instance)


def test_native_fake_cancel(native, monkeypatch):
    monkeypatch.setenv("FREEFALL_FAKE_TTFT_MS", "30000")
    event = threading.Event()

    def cancel_task(line):
        if "处理" in line:
            event.set()

    with pytest.raises(RuntimeError, match="取消"):
        bridge.run_background(
            "Fixture", "do a job", Config(provider="fake:demo", decider="fake"), event, cancel_task, instance="4242:1"
        )
    assert event.is_set()


def test_cancel_during_planning_closes_client(native, monkeypatch):
    event = threading.Event()
    monkeypatch.setenv("FREEFALL_FAKE_TTFT_MS", "30000")
    original = Session.plan

    async def plan(self, *args, **kwargs):
        asyncio.get_running_loop().call_later(0.05, event.set)
        await original(self, *args, **kwargs)

    monkeypatch.setattr(Session, "plan", plan)
    cfg = Config(provider="fake:demo", decider="fake", max_seconds=5)
    with pytest.raises(RuntimeError, match="取消"):
        bridge.run_background("Fixture", "do a job", cfg, event, lambda _: None, instance="4242:1")
    assert event.is_set()
