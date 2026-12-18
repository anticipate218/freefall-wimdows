"""Drive voice and typed requests through a fake stream and real, isolated Word files."""

import asyncio
import threading
from concurrent.futures import ThreadPoolExecutor
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest

from freefall import win_docx, win_voice, win_write

REQUEST = "桌面建个文件，帮我写一份你自己拟定的一份爱情短剧剧本，并且保存和改好格式"
ROUTE = ("https://gateway.example/v1", "test-writer")
SCRIPT = "title|《末班车》\nscene|第一场 站台 夜\nspeaker|小林\ndialogue|你还等我吗？\nend|剧终\nfinish|完成"
BLOCKS = [("scene", "第一场 站台 夜"), ("speaker", "小林"), ("dialogue", "你还等我吗？"), ("end", "剧终")]


@pytest.fixture
def fake(tmp_path, monkeypatch):
    replies = [SCRIPT]

    async def stream(messages, *, images, max_tokens):
        reply = replies.pop(0)
        for i in range(0, len(reply), 7):
            yield reply[i : i + 7]

    cfg = SimpleNamespace(provider="openai:test-writer", base_url=lambda vendor: ROUTE[0])
    model = SimpleNamespace(stream=Mock(side_effect=stream))
    stubs = SimpleNamespace(
        replies=replies,
        stream=model.stream,
        folder=Mock(return_value=tmp_path),
        configuration=Mock(return_value=cfg),
        get_provider=Mock(return_value=model),
        aclose_all=AsyncMock(),
    )
    for name in ["folder", "get_provider", "aclose_all"]:
        monkeypatch.setattr(win_write, name, getattr(stubs, name))
    monkeypatch.setattr(win_voice.win_assistant, "configuration", stubs.configuration)
    forbidden = Mock(side_effect=AssertionError("Writing must be independent of the desktop and microphone"))
    for module, name in (
        (win_voice.win_targets, "foreground_target"),
        (win_voice.win_targets, "matches_foreground"),
        (win_voice.win_targets, "launch"),
        (win_voice.win_bridge, "capture_app"),
        (win_voice.win_bridge, "run_background"),
        (win_voice.win_listen, "listen"),
        (win_voice.win_say, "speak"),
    ):
        monkeypatch.setattr(module, name, forbidden)
    yield stubs
    forbidden.assert_not_called()


def execute(text=REQUEST, **options):
    return win_voice.execute(text, win_voice.Options(**options), None, threading.Event(), lambda _: None)


def until_idle(session):
    events = []
    while True:
        event = session.events.get(timeout=5)
        events.append(event)
        if event[0] == "idle":
            return events


@pytest.mark.parametrize("typed", [True, False])
def test_one_request_to_verified_script_without_foreground(fake, tmp_path, typed):
    session = win_voice.VoiceSession(win_voice.Options(provider="responses", route=ROUTE))
    if typed:
        session.write(REQUEST)
    else:
        session.heard("助手，" + REQUEST)
    events = until_idle(session)
    assert not session.alive()
    assert any(kind == "progress" for kind, _ in events)
    assert [kind for kind, _ in events if kind != "progress"] == ["task", "result", "idle"]
    assert "末班车.docx" in events[-2][1]
    fake.folder.assert_called_once_with("桌面")
    fake.stream.assert_called_once()
    messages = fake.stream.call_args.args[0]
    assert [m.role for m in messages] == ["system", "user"]
    assert messages[1].content == REQUEST
    assert not fake.stream.call_args.kwargs["images"]
    fake.aclose_all.assert_awaited_once()
    script = tmp_path / "末班车.docx"
    assert list(tmp_path.iterdir()) == [script]
    win_docx.verify(script.read_bytes(), "末班车", BLOCKS)


def test_plain_document_with_fullwidth_delimiter(fake, tmp_path):
    fake.replies[:] = ["title｜周报\nheading｜进展\nbody｜已完成初稿。\nfinish｜完成"]
    result = execute("写一份报告保存到我的文档")
    fake.folder.assert_called_once_with("文档")
    assert "周报.docx" in result
    win_docx.verify((tmp_path / "周报.docx").read_bytes(), "周报", [("heading", "进展"), ("body", "已完成初稿。")])


@pytest.mark.parametrize(
    "text",
    [
        "不要写报告",
        "怎么写剧本",
        "帮我写一份报告？",
        "听写，帮我写篇文章",
        "向上滚动",
        "新建文件夹",
        "桌面建个文件夹",
        "新建一个空白文档",
        "请别写报告",
    ],
)
def test_unrelated_or_negative_text_is_not_a_document_request(text):
    assert not win_write.requested(text)


def test_local_document_grammar_is_scoped_to_the_document_type():
    cfg = win_write.LocalConfig(
        provider="openai-compatible:demo", endpoint="http://127.0.0.1:1000/v1", local_key="test-local"
    )
    for script in (True, False):
        payload = win_write._LocalWriter(cfg, script).payload([], [], 4800)
        assert "finish|完成" in payload["grammar"]
        assert ("scene ::=" in payload["grammar"]) is script
        assert "test-local" not in str(payload)


@pytest.mark.parametrize(
    "instruction",
    [
        "放到 E盘",
        r"保存到 D:\work",
        r"存到 \\server\share",
        "放在下载目录",
        "另存为 PDF",
        "输出 .txt",
        "覆盖原文件",
        "发给朋友",
        "上传",
        "根据当前文档",
        "读取屏幕内容",
        "修改原文件",
    ],
)
def test_reject_unsupported_request_before_model_or_file_access(fake, tmp_path, instruction):
    with pytest.raises(ValueError):
        execute("写一份报告，" + instruction)
    fake.configuration.assert_not_called()
    fake.folder.assert_not_called()
    assert not list(tmp_path.iterdir())


@pytest.mark.parametrize("options", [{"readonly": True}, {"pinned": ("Fixture", "123:4")}])
def test_writing_requires_control_and_follow_mode(fake, options):
    with pytest.raises(ValueError):
        execute(**options)
    fake.configuration.assert_not_called()
    fake.folder.assert_not_called()


@pytest.mark.parametrize("route", [None, ("https://other.example", ROUTE[1]), (ROUTE[0], "other-model")])
def test_cloud_request_must_match_explicitly_approved_route(fake, tmp_path, route):
    with pytest.raises(ValueError):
        execute(provider="responses", route=route)
    fake.get_provider.assert_not_called()
    assert not list(tmp_path.iterdir())


def test_incomplete_stream_retries_once_and_publishes_only_revised_text(fake, tmp_path):
    fake.replies.insert(0, "title|旧稿\nbody|待续")
    assert "末班车.docx" in execute()
    assert fake.stream.call_count == 2
    assert [path.name for path in tmp_path.iterdir()] == ["末班车.docx"]
    fake.aclose_all.assert_awaited_once()


@pytest.mark.parametrize("cause", ["timeout", "oversized"])
def test_provider_fault_leaves_no_partial_file_and_closes_transport(fake, tmp_path, cause):
    async def broken(*args, **kwargs):
        yield "title|未完成\n"
        if cause == "timeout":
            raise TimeoutError
        yield "字" * 45001

    fake.stream.side_effect = broken
    with pytest.raises(RuntimeError, match="超时" if cause == "timeout" else "过长"):
        execute()
    fake.stream.assert_called_once()
    fake.aclose_all.assert_awaited_once()
    assert not list(tmp_path.iterdir())


def test_pre_cancelled_request_does_not_resolve_folder_or_model(fake):
    cancel = threading.Event()
    cancel.set()
    with pytest.raises(InterruptedError):
        win_voice.execute(REQUEST, win_voice.Options(), None, cancel, pytest.fail)
    fake.configuration.assert_not_called()
    fake.folder.assert_not_called()


@pytest.mark.parametrize(
    "invalid",
    [
        SCRIPT.removesuffix("finish|完成"),
        SCRIPT.replace("speaker|小林\n", ""),
        SCRIPT.replace("dialogue|", "action|"),
        SCRIPT.replace("scene|", "body|"),
        SCRIPT.replace("end|剧终\n", ""),
        SCRIPT.replace("end|剧终", "title|另一份\nend|剧终"),
        SCRIPT + "\n点击确认",
    ],
)
def test_two_invalid_replies_leave_no_partial_document(fake, tmp_path, invalid):
    fake.replies[:] = [invalid, invalid]
    with pytest.raises(ValueError):
        execute()
    assert fake.stream.call_count == 2
    fake.aclose_all.assert_awaited_once()
    assert not list(tmp_path.iterdir())


def test_stop_cancels_a_stalled_stream_and_rejects_an_overlapping_job(fake, tmp_path):
    entered = threading.Event()
    closed = threading.Event()

    async def stalled(*args, **kwargs):
        try:
            yield "title|开头\n"
            entered.set()
            await asyncio.Event().wait()
        finally:
            closed.set()

    fake.stream.side_effect = stalled
    session = win_voice.VoiceSession(win_voice.Options())
    try:
        session.heard("助手，" + REQUEST)
        assert entered.wait(3)
        with pytest.raises(RuntimeError):
            session.write(REQUEST)
        session.heard("取消任务")
        events = until_idle(session)
        assert any(kind == "stopped" for kind, _ in events)
        assert not any(kind in {"result", "error"} for kind, _ in events)
        assert closed.is_set()
        fake.stream.assert_called_once()
        fake.aclose_all.assert_awaited_once()
        assert not list(tmp_path.iterdir())
    finally:
        session.stop(close=True)


def test_concurrent_saves_keep_existing_file_and_publish_distinct_copies(tmp_path):
    existing = tmp_path / "末班车.docx"
    existing.write_bytes(b"original")
    with ThreadPoolExecutor(max_workers=2) as pool:
        jobs = [pool.submit(win_write.save, tmp_path, "末班车", BLOCKS, threading.Event()) for _ in range(2)]
        files = [job.result() for job in jobs]
    assert {path.name for path in files} == {"末班车 (2).docx", "末班车 (3).docx"}
    assert existing.read_bytes() == b"original"
    assert set(tmp_path.iterdir()) == {existing, *files}
    for path in files:
        win_docx.verify(path.read_bytes(), "末班车", BLOCKS)


def test_write_error_never_publishes_partial_file(monkeypatch, tmp_path):
    with monkeypatch.context() as guard:
        guard.setattr(win_write.os, "fsync", Mock(side_effect=OSError("disk full")))
        with pytest.raises(OSError, match="disk full"):
            win_write.save(tmp_path, "末班车", BLOCKS, threading.Event())
    assert not list(tmp_path.iterdir())


@pytest.mark.parametrize("title", ["CON", "ＬＰＴ１", "NUL", r"..\..\文件", "/:*?<>|", "长" * 96])
def test_model_title_cannot_control_paths_or_use_reserved_names(tmp_path, title):
    path = win_write.save(tmp_path, title, BLOCKS, threading.Event())
    assert path.resolve().parent == tmp_path.resolve()
    assert path.suffix == ".docx" and 1 <= len(path.stem) <= 54
    assert path.stem.upper() not in {"CON", "LPT1", "NUL"}
    win_docx.verify(path.read_bytes(), title, BLOCKS)


@pytest.mark.parametrize("cancel_during_verify", [True, False])
def test_cancellation_or_verification_error_before_publication_removes_pending_file(
    monkeypatch, tmp_path, cancel_during_verify
):
    cancel = threading.Event()

    def verify_before_publish(*args):
        assert len(list(tmp_path.glob(".freefall-*.tmp"))) == 1
        if cancel_during_verify:
            cancel.set()
        else:
            raise ValueError("invalid document")

    monkeypatch.setattr(win_docx, "verify", verify_before_publish)
    with pytest.raises(InterruptedError if cancel_during_verify else ValueError):
        win_write.save(tmp_path, "末班车", BLOCKS, cancel)
    assert not list(tmp_path.iterdir())
