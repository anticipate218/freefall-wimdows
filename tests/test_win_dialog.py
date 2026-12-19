"""Voice conversation must never depend on or capture an unrelated window."""

import asyncio
import threading
from dataclasses import replace
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest

from freefall import win_bridge, win_dialog as dialog, win_targets, win_voice
from freefall.providers.base import Delta, ProviderError
from freefall.win_profiles import Profile

PROFILE = Profile("测试", "responses", "https://example.org/v1", "voice-demo", "synthetic-key-used-in-test")
OPTS = win_voice.Options(provider=PROFILE, route=(PROFILE.url, PROFILE.model))


@pytest.mark.parametrize(
    "prompt",
    [
        "你好，有人在吗？",
        "讲个笑话吧",
        "我今天有点累",
        "给我起几个有趣的名字",
        "请问，光为什么会折射？",
        "帮我解释一下什么是量子力学",
        "英语里，下午好怎么说？",
        "帮 我 翻 译 一 下 Hello World",
        "请把 Good morning 翻译成中文",
        "翻译成英文：这个窗口打不开",
        "翻译这句话：我爱你。",
        "把「关闭这个窗口」翻译成英文",
        "解释一下操作系统窗口的原理",
        "解释一下窗口函数",
        "什么是窗口函数？",
        "我想了解这个世界",
        "给我一句广告文案",
        "How do you make coffee?",
        "What is GitHub?",
        "再举个例子。",
    ],
)
def test_chat_does_not_follow_window(prompt):
    assert dialog.requested(prompt)
    assert dialog.requested(prompt, has_target=False)


@pytest.mark.parametrize(
    "prompt",
    [
        "告诉我画面内容",
        "帮我翻译当前页面",
        "这个窗口显示什么？",
        "描述画面",
        "帮我看看屏幕上有什么",
        "总结网页内容",
        "这是什么",
        "识别图片中的文字",
        "有按钮吗？",
        "现在的应用是什么",
        "现在打开的软件是什么",
        "我现在在哪个页面",
        "这道题怎么做",
        "识别一下我电脑上的东西",
        "翻译这一段文字",
        "这张图里有几只猫",
        "看看主屏上有什么",
        "帮我识别全屏内容",
        "电脑桌面上都有什么",
        "这个报错什么意思",
        "what is on the screen?",
        "read this page",
    ],
)
def test_explicit_visual_requests_keep_their_target(prompt):
    assert not dialog.requested(prompt)
    assert not dialog.requested(prompt, has_target=False)
    assert dialog.visual_question(prompt)
    assert dialog.explicit_visual(prompt)


@pytest.mark.parametrize(
    "prompt",
    [
        "如何删除文件？",
        "怎么设置 Windows 密码？",
        "请问如何切换应用？",
        "看看",
        "翻译成英文：请打开窗口。",
        "打开计算器好吗",
    ],
)
def test_unrelated_questions_do_not_authorize_display_capture(prompt):
    assert not dialog.explicit_visual(prompt)


@pytest.mark.parametrize(
    "prompt",
    [
        "向 下 滚 动。",
        "往上翻页",
        "下一页",
        "翻到顶部",
        "助手输入框填写你好",
        "在 Name 输入框填写 Maple",
        "请点击确定按钮",
        "请你帮我按下开始按钮",
        "输入文字你好",
        "听写，早上好",
        "请给我打开其他应用",
        "我想让你打开浏览器",
        "请按回车键",
        "请点确定",
        "回到上一页",
        "请你帮我按开始按钮",
        "按一下搜索按钮",
        "换到第二个标签页",
        "在浏览器搜索明天天气",
        "删除文件",
        "发送邮件",
        "提交表单",
        "请输入密码",
        "send message",
        "click the button",
        "scroll down",
        " ",
        "a\nb",
        "a" * 501,
    ],
)
def test_commands_do_not_leak_into_chat(prompt):
    assert not dialog.requested(prompt)
    assert not dialog.requested(prompt, has_target=False)


def test_implicit_request_depends_on_available_view():
    assert not dialog.requested("请翻译一下")
    assert dialog.requested("请翻译一下", has_target=False)


def test_button_names_do_not_turn_risky_actions_into_screenshots():
    assert not dialog.visual_question("删除按钮")


@pytest.fixture
def fake(monkeypatch):
    parts = ["你好", "，世界！"]

    async def stream(messages, *, images, max_tokens):
        assert not images and 0 < max_tokens <= 1600
        for part in parts:
            if isinstance(part, Exception):
                raise part
            yield part

    model = SimpleNamespace(stream=Mock(side_effect=stream))
    provider = Mock(return_value=model)
    close = AsyncMock()
    monkeypatch.setattr(dialog, "get_provider", provider)
    monkeypatch.setattr(dialog, "aclose_all", close)
    forbidden = Mock(side_effect=AssertionError("A text reply must not touch a window"))
    for module, methods in (
        (win_targets, ["foreground_target", "matches_foreground", "launch"]),
        (win_bridge, ["capture_app", "run_background"]),
        (dialog.win_assistant, ["_inference"]),
        (win_voice.win_observe, ["read"]),
    ):
        for method in methods:
            monkeypatch.setattr(module, method, forbidden)
    yield SimpleNamespace(parts=parts, stream=model.stream, provider=provider, close=close)
    forbidden.assert_not_called()


def ask(prompt="你好", opts=OPTS, cancel=None):
    return dialog.answer(prompt, opts, cancel or threading.Event(), lambda _: None)


@pytest.mark.parametrize("typed", [True, False])
def test_chat_across_real_session_with_screen_enabled_and_no_window(fake, monkeypatch, typed):
    def listen(stop, heard, ready, *args):
        ready()
        stop.wait(5)

    def wait(session, expected):
        result = None
        while True:
            kind, value = session.events.get(timeout=3)
            assert kind != "error", value
            if kind == "result":
                result = value
            if kind == expected:
                return result

    monkeypatch.setattr(win_voice.win_listen, "listen", listen)
    session = win_voice.VoiceSession(replace(OPTS, screen=True, wake=False))
    try:
        session.start()
        wait(session, "ready")
        submit = session.submit if typed else session.heard
        submit("把 Hello World 翻译成中文")
        assert wait(session, "idle") == "你好，世界！"
        submit("换个说法")
        assert wait(session, "idle") == "你好，世界！"
        assert fake.stream.call_count == 2
        messages = fake.stream.call_args.args[0]
        assert [m.role for m in messages] == ["system", "assistant", "user"]
        assert messages[1].content == "你好，世界！"
    finally:
        session.stop(close=True)
        session._listener.join(timeout=2)
    assert not session._previous and not session.alive()


def test_only_the_question_goes_to_the_approved_model(fake):
    prompt = "把 Hello World 翻译成中文"
    assert ask(prompt) == "你好，世界！"
    provider, cfg = fake.provider.call_args.args
    assert provider == "openai:voice-demo" and cfg.base_url("openai") == PROFILE.url
    assert cfg.api_key("openai") == PROFILE.key
    assert not cfg.log_sessions
    messages = fake.stream.call_args.args[0]
    assert [m.role for m in messages] == ["system", "user"]
    assert messages[1].content == prompt
    assert PROFILE.key not in repr(messages)
    fake.close.assert_awaited_once()


@pytest.mark.parametrize("prompt", ["如何删除文件？", "怎么设置 Windows 密码？", "打开计算器好吗"])
def test_no_incidental_display_capture_for_unrelated_questions(fake, prompt):
    opts = replace(OPTS, screen=True)
    with pytest.raises(ValueError):
        win_voice.execute(prompt, opts, None, threading.Event(), lambda _: None)
    fake.provider.assert_not_called()


@pytest.mark.parametrize("route", [None, (PROFILE.url, "other"), ("https://other.example", PROFILE.model)])
def test_different_destination_is_rejected_before_sending(fake, route):
    with pytest.raises(ValueError, match="变化"):
        ask(opts=replace(OPTS, route=route))
    fake.provider.assert_not_called()


@pytest.mark.parametrize(
    ("prompt", "label", "carry"),
    [
        ("换个说法", dialog.LABEL, True),
        ("再举个例子", dialog.LABEL, True),
        ("翻译成英文", dialog.LABEL, True),
        ("你刚才的回答是什么意思？", dialog.LABEL, True),
        ("我想听音乐", dialog.LABEL, False),
        ("翻译成英文", "磁盘空间", False),
        ("再举个例子", "上次结果", False),
    ],
)
def test_followup_never_sends_a_previous_window_or_query(fake, prompt, label, carry):
    ask(prompt, replace(OPTS, previous=((label, "prior text"),)))
    messages = fake.stream.call_args.args[0]
    history = [m.content for m in messages if m.role == "assistant"]
    assert history == (["prior text"] if carry else [])
    assert messages[-1].content == prompt


def test_model_output_is_text_and_is_never_executed(fake):
    fake.parts[:] = ["点击按钮\n", PROFILE.key]
    assert ask() == "点击按钮\n[redacted]"


def test_cancel_before_start_does_not_load_configuration(fake, monkeypatch):
    cancel = threading.Event()
    cancel.set()
    monkeypatch.setattr(dialog.win_assistant, "configuration", pytest.fail)
    with pytest.raises(InterruptedError):
        ask(cancel=cancel)
    fake.provider.assert_not_called()


def test_cancel_during_stream_before_first_token(fake):
    cancel = threading.Event()
    aborted = threading.Event()

    async def wait_for_token(*args, **kwargs):
        cancel.set()
        try:
            await asyncio.sleep(4)
            yield "too late"
        finally:
            aborted.set()

    fake.stream.side_effect = wait_for_token
    with pytest.raises(InterruptedError):
        ask(cancel=cancel)
    assert aborted.is_set()
    fake.close.assert_awaited_once()


def test_replayed_deltas_are_not_duplicated(fake):
    fake.parts[:] = [Delta("abc", 0), Delta("abc", 0), Delta("d", 3)]
    assert ask() == "abcd"


@pytest.mark.parametrize("parts", [[], ["  "], ["a" * 12001], [Delta("x", 2)], [Delta("abc", 0), Delta("xyz", 0)]])
def test_empty_or_unusable_stream_does_not_publish_a_partial_reply(fake, parts):
    fake.parts[:] = parts
    with pytest.raises(ValueError):
        ask()
    fake.close.assert_awaited_once()


@pytest.mark.parametrize("reason", ["HTTP 401", "HTTP 500"])
def test_service_errors_hide_provider_details(fake, reason):
    fake.parts[:] = [ProviderError(reason + " " + PROFILE.key)]
    with pytest.raises(RuntimeError) as error:
        ask()
    assert PROFILE.key not in str(error.value)
    fake.close.assert_awaited_once()
