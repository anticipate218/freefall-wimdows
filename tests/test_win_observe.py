"""Only generated pixels, synthetic foreground ownership and dummy providers."""

import os
from dataclasses import replace
from threading import Event
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest
from PIL import Image

from freefall import win_assistant, win_bridge, win_dialog, win_flow, win_observe, win_targets, win_voice

ROUTE = ("https://example.org/v1", "test-vision")
OPTS = win_voice.Options(provider="responses", route=ROUTE, screen=True, wake=False)
TARGET = ("NotePad", "988:100")


@pytest.fixture
def stubs(monkeypatch):
    cfg = SimpleNamespace(provider="openai:test-vision", base_url=lambda vendor: ROUTE[0])
    mock = SimpleNamespace(
        grab=Mock(side_effect=lambda **kw: Image.new("RGB", (300, 200))),
        configuration=Mock(return_value=cfg),
        inference=AsyncMock(return_value='{"answer":"测试内容","points":[]}'),
        app=Mock(return_value=SimpleNamespace(info={"freefall_instance": TARGET[1]}, size=(110, 100))),
        answer=Mock(return_value="回答"),
        run=Mock(side_effect=AssertionError("No input")),
    )
    monkeypatch.setattr(win_observe, "sys", SimpleNamespace(platform="win32"))
    monkeypatch.setattr(win_observe.ImageGrab, "grab", mock.grab)
    monkeypatch.setattr(win_assistant, "configuration", mock.configuration)
    monkeypatch.setattr(win_assistant, "_inference", mock.inference)
    monkeypatch.setattr(win_bridge, "capture_app", mock.app)
    monkeypatch.setattr(win_bridge, "run_background", mock.run)
    monkeypatch.setattr(win_targets, "matches_foreground", lambda *a: a == TARGET)
    monkeypatch.setattr(win_targets, "single_target", lambda name: TARGET if name.casefold() == "notepad" else None)
    monkeypatch.setattr(win_dialog, "answer", mock.answer)
    return mock


def run(text, options=OPTS, target=None):
    return win_voice.execute(text, options, target, Event(), lambda _: None)


@pytest.mark.parametrize(
    "text", ["翻译当前页面", "读出这个窗口的提示", "这张图上是什么", "我现在在干什么", "这是什么？"]
)
def test_no_app_needs_explicit_scope(stubs, text):
    with pytest.raises(ValueError, match="读屏"):
        run(text, replace(OPTS, screen=False))
    stubs.grab.assert_not_called()
    stubs.configuration.assert_not_called()
    assert run(text) == "测试内容"
    stubs.grab.assert_called_once_with(all_screens=False, include_layered_windows=True)
    stubs.inference.assert_awaited_once()
    stubs.run.assert_not_called()
    stubs.app.assert_not_called()


def test_prefer_target_and_never_expand_a_pin(stubs):
    assert run("看看这个报错", target=TARGET) == "测试内容"
    assert run("看看主屏上是什么", replace(OPTS, pinned=TARGET), TARGET) == "测试内容"
    assert stubs.app.call_count == 2
    stubs.grab.assert_not_called()
    assert run("我现在的屏幕上有哪些内容", target=TARGET) == "测试内容"
    stubs.grab.assert_called_once()


@pytest.mark.parametrize("text", ["点击那个按钮", "打开其它软件", "删除文件", "告诉我屏幕上的密码", "提交表单"])
def test_do_not_expand_actions_to_screen(stubs, text):
    with pytest.raises(ValueError):
        run(text)
    stubs.grab.assert_not_called()
    stubs.inference.assert_not_called()
    stubs.run.assert_not_called()


@pytest.mark.parametrize(
    "text", ["翻译这句话：打开记事本", "翻译成英文：帮我写一篇故事", "把「关闭这个窗口」翻译成英文"]
)
def test_quote_is_never_a_command(stubs, text):
    assert run(text, target=TARGET) == "回答"
    stubs.grab.assert_not_called()
    stubs.app.assert_not_called()
    stubs.run.assert_not_called()


def test_route_and_cancellation_checked_before_grab(stubs):
    with pytest.raises(ValueError, match="变化"):
        run("看看屏幕", replace(OPTS, route=None))
    cancel = Event()
    stubs.configuration.side_effect = lambda *a: cancel.set()
    with pytest.raises(InterruptedError):
        win_observe.read("看看主屏", OPTS, cancel, pytest.fail)
    stubs.grab.assert_not_called()


def test_explicit_app_is_not_an_unrelated_foreground(stubs):
    assert "测试内容" in run("帮我读一下记事本里的内容", target=("Other", "101:8"))
    assert stubs.app.call_args.args[0] == "NotePad"
    with pytest.raises(ValueError, match="可见"):
        run("看看微信上有什么")
    stubs.grab.assert_not_called()
    stubs.answer.assert_not_called()


@pytest.mark.parametrize(
    ("text", "action", "app"),
    [
        ("请帮我翻译浏览器当前页面", "read", "浏览器"),
        ("在浏览器中这个错误是什么意思？", "read", "浏览器"),
        ("看看微信上有什么", "read", "微信"),
        ("记事本里输入文字你好", "act", "记事本"),
        ("在记事本里向下滚动", "act", "记事本"),
        ("识别屏幕上的文字并保存到桌面", "read", ""),
    ],
)
def test_natural_order(text, action, app):
    plan = win_flow.plan(text)
    assert plan and not plan.error
    assert (plan.steps[0].action, plan.steps[0].app) == (action, app)


def test_hidden_app_focus_is_never_guessed(monkeypatch):
    owner = win_targets._Target("NotePad.exe", 988, 100)
    state = SimpleNamespace(active=3, owner=owner)
    windows = SimpleNamespace(
        gui=SimpleNamespace(GetForegroundWindow=lambda: state.active),
        proc=SimpleNamespace(GetWindowThreadProcessId=lambda h: (4, os.getpid() if h == 3 else 988)),
        target=lambda h: state.owner if h == 1 else None,
        errors=(OSError,),
    )
    monkeypatch.setattr(win_targets, "sys", SimpleNamespace(platform="win32"))
    monkeypatch.setattr(win_targets, "_windows", lambda: windows)
    focus = win_targets.CompanionFocus()
    assert focus.current() is None
    state.active = 1
    assert focus.current() == TARGET
    state.active = 3
    assert focus.current() == TARGET
    state.owner = win_targets._Target("NotePad.exe", 988, 101)
    assert focus.current() is None
    state.active = 1
    assert focus.current() == ("NotePad", "988:101")
    state.active = 2
    assert focus.current() is None
    state.active = 3
    assert focus.current() is None
