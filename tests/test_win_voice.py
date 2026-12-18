"""Voice command routing with synthetic phrases and isolated targets."""

import threading
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest

from freefall import win_voice as voice

TARGET = ("Fixture", "123:4")
ROUTE = ("https://gateway.example/v1", "test-vision")


@pytest.fixture(autouse=True)
def stubs(monkeypatch):
    """No desktop, speech hardware, credentials or provider calls."""
    image = SimpleNamespace(info={"freefall_instance": TARGET[1]}, size=(200, 100))
    cfg = SimpleNamespace(provider="openai:test-vision", base_url=lambda vendor: ROUTE[0])
    mocks = SimpleNamespace(
        foreground_target=Mock(return_value=TARGET),
        matches_foreground=Mock(return_value=True),
        launch=Mock(return_value="Notepad"),
        configuration=Mock(return_value=cfg),
        _inference=AsyncMock(return_value='{"answer":"是测试窗口","points":[]}'),
        run_background=Mock(return_value="客户端确认\n请核对\n\n模型回复\n完成"),
        capture_app=Mock(return_value=image),
        listen=Mock(),
        speak=Mock(),
    )
    for module, names in (
        (voice.win_targets, ["foreground_target", "matches_foreground", "launch"]),
        (voice.win_assistant, ["configuration", "_inference"]),
        (voice.win_bridge, ["run_background", "capture_app"]),
        (voice.win_listen, ["listen"]),
        (voice.win_say, ["speak"]),
    ):
        for name in names:
            monkeypatch.setattr(module, name, getattr(mocks, name))
    monkeypatch.setattr(voice, "redact", lambda text: text.replace("private", "[hidden]"))
    return mocks


def run(text, target=TARGET, **kwargs):
    return voice.execute(text, voice.Options(**kwargs), target, threading.Event(), lambda _: None)


def until(session, event):
    events = []
    while True:
        item = session.events.get(timeout=3)
        events.append(item)
        if item[0] == event:
            return events


@pytest.mark.parametrize(
    ("spoken", "line"),
    [
        ("往 下 滚 动。", "scroll down"),
        ("向上滚动一点", "scroll up 1"),
        ("下一页", "page down"),
        ("向上翻一页", "page up"),
        ("听写，早上好", 'type "早上好"'),
        ("请输入文字：hello world", 'type "hello world"'),
    ],
)
def test_instant_command_keeps_the_bridge_without_loading_model(stubs, spoken, line):
    stubs.run_background.return_value = "客户端确认\n请核对\n\n模型回复\ninstant: internal details"
    assert run(spoken) == "客户端确认"
    stubs.configuration.assert_not_called()
    stubs._inference.assert_not_called()
    name, command, cfg, *_ = stubs.run_background.call_args.args
    assert (name, command) == (TARGET[0], line)
    assert voice.instant.match(command, platform="windows")
    assert cfg.decider == "local" and not cfg.drive_allowed and not cfg.log_sessions
    assert stubs.run_background.call_args.kwargs["instance"] == TARGET[1]


@pytest.mark.parametrize("text", ["不要向上滚动", "输入文字", '听写 a"b', "听写a\nb", "向下滚动并点击"])
def test_no_partial_or_ambiguous_fast_match(text):
    assert voice.fast_line(text) is None


def test_button_intent_requires_exactly_one_visible_enabled_match(stubs):
    buttons = {1: {"title": "开始", "role": "button"}, 2: {"title": "取消", "role": "button"}}
    table = SimpleNamespace(elements=buttons, truncated=False)
    intent = voice.instant.windows_button("点击「开始」按钮")
    assert voice.instant.button_line(intent, table) == "press #1"
    assert voice.fast_line("点击按钮") == "点击按钮"
    assert not voice.instant.windows_button("不要点击开始按钮")
    assert not voice.instant.windows_button("点击按钮后再点一次")
    with pytest.raises(voice.instant.InstantError):
        voice.instant.button_line(voice.instant.windows_button("点击按钮"), table)
    buttons[2]["title"] = "开始"
    with pytest.raises(voice.instant.InstantError):
        voice.instant.button_line(intent, table)
    del buttons[2]
    buttons[1]["enabled"] = False
    with pytest.raises(voice.instant.InstantError):
        voice.instant.button_line(intent, table)
    table.truncated = True
    buttons[1]["enabled"] = True
    with pytest.raises(voice.instant.InstantError):
        voice.instant.button_line(intent, table)
    run("点击开始按钮")
    stubs.configuration.assert_not_called()
    assert stubs.run_background.call_args.args[2].provider == voice.instant.WINDOWS_INSTANT


@pytest.mark.parametrize(("text", "readonly"), [("向下滚动", True), ("描述画面", False), ("有按钮吗？", False)])
def test_read_only_and_questions_never_act(stubs, text, readonly):
    assert run(text, readonly=readonly) == "是测试窗口"
    stubs.capture_app.assert_called_once()
    stubs._inference.assert_awaited_once()
    stubs.run_background.assert_not_called()
    stubs.launch.assert_not_called()


def test_stale_read_rejected_before_sending_pixels(stubs):
    stubs.capture_app.return_value.info["freefall_instance"] = "123:5"
    with pytest.raises(RuntimeError, match="实例"):
        run("描述画面")
    stubs._inference.assert_not_called()


def test_route_pinned_through_execution(stubs):
    assert voice.route("local") is None
    stubs.configuration.assert_not_called()
    assert voice.route("responses") == ROUTE
    assert run("点击工具栏", provider="responses", route=ROUTE) == "客户端确认\n完成"
    check = stubs.run_background.call_args.kwargs["in_scope"]
    assert check()
    stubs.matches_foreground.return_value = False
    assert not check()
    stubs.matches_foreground.assert_called_with(*TARGET)


@pytest.mark.parametrize("route", [None, (ROUTE[0], "other-model"), ("https://other.example", ROUTE[1])])
def test_unapproved_route_blocks_model_and_actions(stubs, route):
    with pytest.raises(ValueError):
        run("点击按钮", provider="responses", route=route)
    stubs.run_background.assert_not_called()
    stubs._inference.assert_not_called()


def test_pinned_requires_matching_instance_and_ignores_focus(stubs):
    with pytest.raises(RuntimeError):
        run("点击菜单", ("Fixture", "123:5"), pinned=TARGET)
    stubs.run_background.assert_not_called()
    run("点击菜单", pinned=TARGET)
    stubs.matches_foreground.assert_not_called()
    assert stubs.run_background.call_args.kwargs["instance"] == TARGET[1]
    assert stubs.run_background.call_args.kwargs["in_scope"] is None


def test_foreground_changed_while_loading_model(stubs):
    stubs.matches_foreground.side_effect = [True, False]
    with pytest.raises(RuntimeError, match="前台"):
        run("点击菜单")
    stubs.run_background.assert_not_called()


def test_focus_changed_during_capture_cannot_upload_pixels(stubs):
    stubs.matches_foreground.side_effect = [True, True, False]
    with pytest.raises(RuntimeError, match="前台"):
        run("告诉我画面内容", provider="responses", route=ROUTE)
    stubs.capture_app.assert_called_once()
    stubs._inference.assert_not_called()


def test_cancellation_while_configuring_discards_command(stubs):
    cancel = threading.Event()

    def configure(*args):
        cancel.set()
        return stubs.configuration.return_value

    stubs.configuration.side_effect = configure
    with pytest.raises(InterruptedError):
        voice.execute("点击左侧菜单", voice.Options(), TARGET, cancel, pytest.fail)
    stubs.run_background.assert_not_called()


@pytest.mark.parametrize("text", ["删除文件", "提交表单", "输入文字密码", "send message"])
def test_risky_commands_stop_locally(stubs, text):
    with pytest.raises(ValueError):
        run(text)
    stubs.configuration.assert_not_called()
    stubs.run_background.assert_not_called()


def test_launch_only_when_following_and_acting(stubs):
    with pytest.raises(ValueError):
        run("打开记事本", readonly=True)
    with pytest.raises(ValueError):
        run("打开记事本", pinned=TARGET)
    with pytest.raises(ValueError):
        run("打开其他应用", None)
    stubs.launch.assert_not_called()
    assert "Notepad" in run("打开记事本", None)
    assert stubs.launch.call_args.args[0] == "notepad"
    stubs.configuration.assert_not_called()
    stubs.run_background.assert_not_called()


def test_cancel_before_launch(stubs):
    cancel = threading.Event()
    cancel.set()
    with pytest.raises(InterruptedError):
        voice.execute("打开记事本", voice.Options(), None, cancel, pytest.fail)
    stubs.launch.assert_not_called()


def test_partial_is_display_only_and_changed_target_discards_final(stubs):
    session = voice.VoiceSession(voice.Options())
    session.partial("你好，助手，向下")
    assert session.events.get(timeout=1)[0] == "partial"
    stubs.run_background.assert_not_called()
    stubs.foreground_target.return_value = ("Fixture", "123:6")
    session.heard("你好，助手，向下滚动")
    assert session.events.get(timeout=1)[0] == "error"
    stubs.run_background.assert_not_called()
    assert not session.alive()


def test_pinned_app_works_independently_of_current_foreground(stubs):
    session = voice.VoiceSession(voice.Options(pinned=TARGET))
    session.partial("助手，点击")
    session.heard("助手，点击按钮")
    until(session, "idle")
    assert stubs.run_background.call_args.args[:2] == ("Fixture", "点击按钮")
    stubs.foreground_target.assert_not_called()
    stubs.matches_foreground.assert_not_called()


def test_stop_also_disarms_one_shot_wake(stubs):
    session = voice.VoiceSession(voice.Options())
    session.heard("助手")
    until(session, "armed")
    session.heard("停止")
    until(session, "stopped")
    session.heard("点击按钮")
    stubs.run_background.assert_not_called()
    assert session.events.empty()


def test_wake_is_one_use_and_expires(stubs, monkeypatch):
    now = 100
    monkeypatch.setattr(voice, "time", SimpleNamespace(monotonic=lambda: now))
    session = voice.VoiceSession(voice.Options())
    session.heard("向下滚动")
    assert session.events.empty()
    session.heard("助手")
    assert session.events.get(timeout=1)[0] == "armed"
    now += 8
    session.heard("向下滚动")
    assert session.events.empty()
    session.heard("小 助 手")
    now += 1
    session.heard("向下滚动")
    events = until(session, "idle")
    assert any(kind == "result" for kind, _ in events)
    session.heard("向下滚动")
    assert session.events.empty()
    stubs.run_background.assert_called_once()
    stubs.speak.assert_not_called()


@pytest.mark.parametrize("control", ["停止。", "取消任务", "关闭麦克风"])
def test_recognition_stops_active_work_and_does_not_queue_another(stubs, control):
    entered = threading.Event()
    interrupted = threading.Event()

    def busy(name, text, cfg, cancel, progress, **kw):
        entered.set()
        if cancel.wait(3):
            interrupted.set()
        return "late reply"

    stubs.run_background.side_effect = busy
    session = voice.VoiceSession(voice.Options(speak=True))
    try:
        session.heard("助手，点击按钮")
        assert entered.wait(2)
        session.heard("助手，向下滚动")
        session.heard(control)
        events = until(session, "idle")
        assert interrupted.is_set() and not session.alive()
        assert session.closed.is_set() == (control == "关闭麦克风")
        assert not any(kind == "result" for kind, _ in events)
        stubs.run_background.assert_called_once()
        stubs.speak.assert_not_called()
    finally:
        session.stop(close=True)


def test_stop_during_target_resolution_invalidates_command(stubs):
    session = voice.VoiceSession(voice.Options())

    def lookup():
        session.stop()
        return TARGET

    stubs.foreground_target.side_effect = lookup
    session.heard("助手，向下滚动")
    assert not session.alive()
    assert session.events.get(timeout=1)[0] == "stopped"
    assert session.events.empty()
    stubs.run_background.assert_not_called()


def test_phrase_started_during_previous_task_is_never_replayed(stubs):
    session = voice.VoiceSession(voice.Options())

    def during_action(*args, **kwargs):
        session.partial("助手向上")
        return "ok"

    stubs.run_background.side_effect = during_action
    session.heard("助手向下滚动")
    until(session, "idle")
    session.heard("助手向上滚动")
    assert session.events.empty()
    stubs.run_background.assert_called_once()


def test_cancel_speech_and_ignore_immediate_echo(stubs):
    started = threading.Event()
    cancelled = threading.Event()

    def playback(text, cancel):
        started.set()
        if cancel.wait(3):
            cancelled.set()

    stubs.speak.side_effect = playback
    session = voice.VoiceSession(voice.Options(wake=False, speak=True))
    try:
        session.heard("点击按钮")
        assert started.wait(2)
        session.partial("停止")
        until(session, "idle")
        assert cancelled.is_set()
        session.heard("助手，点击按钮")
        assert session.events.empty()
        stubs.run_background.assert_called_once()
    finally:
        session.stop(close=True)


def test_listener_disconnect_closes_and_discards_late_phrases(stubs):
    def disconnect(cancel, heard, ready, partial, level):
        ready()
        raise RuntimeError("device private")

    stubs.listen.side_effect = disconnect
    session = voice.VoiceSession(voice.Options())
    session.start()
    events = until(session, "off")
    assert ("device", "device [hidden]") in events and session.closed.is_set()
    session.heard("助手，向下滚动")
    session.partial("助手，点击")
    assert session.events.empty()
    stubs.run_background.assert_not_called()


def test_new_entry_dispatches_real_document_writer(monkeypatch, stubs):
    writer = Mock(return_value="docx")
    monkeypatch.setattr(voice.win_write, "create", writer)
    session = voice.VoiceSession(voice.Options())
    session.submit("写一个故事")
    assert session.events.get(timeout=2)[0] == "task"
    assert session.events.get(timeout=2) == ("result", "docx")
    until(session, "idle")
    assert writer.call_count == 1 and not session.alive()
    stubs.listen.assert_not_called()
    stubs.foreground_target.assert_not_called()


def test_system_and_sort_are_scoped(monkeypatch, stubs):
    run_plan = Mock(return_value="ok")
    monkeypatch.setattr(voice.win_tasks, "run", run_plan)
    disk = "我桌面的此电脑看看我的各个盘符还有多少"
    assert run(disk, target=None, readonly=True) == "ok"
    assert run("做一个排序算法可视化", target=None) == "ok"
    with pytest.raises(ValueError):
        run(disk, pinned=TARGET)
    with pytest.raises(ValueError):
        run("做一个排序算法可视化", readonly=True)
    assert run_plan.call_count == 2
    stubs.configuration.assert_not_called()
    stubs.capture_app.assert_not_called()


def test_typed_window_action_does_not_guess_focus(stubs):
    session = voice.VoiceSession(voice.Options())
    session.submit("向下滚动")
    until(session, "error")
    until(session, "idle")
    stubs.foreground_target.assert_not_called()
    stubs.run_background.assert_not_called()
    pinned = voice.VoiceSession(voice.Options(pinned=TARGET))
    pinned.submit("向下滚动")
    until(pinned, "idle")
    assert stubs.run_background.call_count == 1
