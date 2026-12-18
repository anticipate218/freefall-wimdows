"""Continuous dictation tests. Only mock input or synthetic in-memory audio."""

import sys
import threading
from concurrent.futures import ThreadPoolExecutor
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from freefall import win_listen as voice


@pytest.fixture
def sapi(monkeypatch):
    engine, audio, connection = Mock(), Mock(), Mock()
    engine.GetRecognizers.return_value.Count = 1
    com = Mock(com_error=type("COMError", (Exception,), {}))

    def dispatch(obj):
        if obj == "SAPI.SpInprocRecognizer":
            return engine
        if obj == "SAPI.SpMMAudioIn":
            return audio
        if obj is None:
            raise com.com_error("private content")
        return SimpleNamespace(PhraseInfo=SimpleNamespace(GetText=lambda: obj))

    make = Mock(side_effect=dispatch)
    for name, module in {
        "pythoncom": com,
        "pywintypes": SimpleNamespace(IID=str),
        "win32event": Mock(),
        "win32com.client.dynamic": SimpleNamespace(Dispatch=make),
        "win32com.client.connect": SimpleNamespace(SimpleConnection=connection),
    }.items():
        monkeypatch.setitem(sys.modules, name, module)
    monkeypatch.setattr(voice, "sys", SimpleNamespace(platform="win32"))
    return engine, audio, connection, com, make


def test_precancel_never_opens_a_device(sapi):
    cancel = threading.Event()
    cancel.set()
    voice.listen(cancel, pytest.fail, pytest.fail)
    sapi[-1].assert_not_called()


def test_missing_language_does_not_open_mic(sapi):
    engine, _, _, com, make = sapi
    engine.GetRecognizers.return_value.Count = 0
    with pytest.raises(RuntimeError, match="语音识别组件"):
        voice.listen(threading.Event(), pytest.fail, pytest.fail)
    make.assert_called_once_with("SAPI.SpInprocRecognizer")
    com.CoUninitialize.assert_called_once()


def test_continuous_stream_orders_events_and_honors_stop(sapi):
    engine, audio, connection, com, _ = sapi
    results = []
    cancel = threading.Event()

    def pump():
        ev = connection.call_args.args[1]
        ev.StartStream(1, 0)
        ev.Hypothesis(1, 1, "打")
        ev.Hypothesis(1, 2, "打开")
        ev.Recognition(1, 3, 0, " 打开记事本 ")
        ev.Recognition(1, 4, 0, " ")
        ev.Recognition(1, 5, 2, "emulated")
        ev.Recognition(1, 6, 16, "resent")
        ev.Hypothesis(1, 7, "取消")
        ev.FalseRecognition(1, 8, None)
        ev.Recognition(1, 9, 0, "停止")
        ev.Recognition(1, 10, 0, "queued after stop")

    def heard(line):
        results.append(("final", line))
        if line == "停止":
            cancel.set()

    com.PumpWaitingMessages.side_effect = pump
    voice.listen(cancel, heard, lambda: results.append("ready"), lambda text: results.append(("partial", text)))
    assert results == ["ready", ("partial", "打开"), ("final", "打开记事本"), ("partial", ""), ("final", "停止")]
    assert engine.AudioInputStream is audio and engine.State == 3
    assert engine.CreateRecoContext.return_value.RetainedAudio == 0
    connection.return_value.Disconnect.assert_called_once()
    com.CoUninitialize.assert_called_once()


def test_meter_coalesces_peaks_without_audio_buffers(sapi):
    engine, _, connection, com, _ = sapi
    engine.CreateRecoContext.return_value.EventInterests = 0
    cancel = threading.Event()
    levels = []

    def pump():
        events = connection.call_args.args[1]
        events.StartStream(1, 0)
        events.AudioLevel(1, 0, 30)
        events.AudioLevel(1, 0, 78)
        events.AudioLevel(1, 0, 9)

    def report(peak):
        levels.append(peak)
        cancel.set()

    com.PumpWaitingMessages.side_effect = pump
    voice.listen(cancel, pytest.fail, lambda: None, level=report)
    assert levels == [78]
    assert engine.CreateRecoContext.return_value.EventInterests & (1 << 16)


@pytest.mark.parametrize("second", ["写入记事本", "保存到桌面", "生成表格和可视化报告然后打开报告"])
def test_explicit_continuation_is_one_command(second):
    sent, shown = [], []
    clauses = voice._Clauses(sent.append, shown.append)
    first = "小助手，查看磁盘空间然后"
    clauses.receive("final", first)
    assert sent == [] and shown == [first]
    clauses.receive("partial", second[:2])
    clauses.receive("final", second)
    assert sent == [first + second]


@pytest.mark.parametrize("control", ["停止", "取消任务", "关闭语音", "关闭麦克风"])
def test_interrupt_bypasses_unfinished_clause(control):
    sent = []
    clauses = voice._Clauses(sent.append, None)
    clauses.receive("final", "打开计算器然后")
    clauses.receive("final", control)
    clauses.receive("final", "打开计算器然后" + control)
    clauses.receive("final", "打开画图")
    assert sent == [control, control, "打开画图"]


def test_dangling_connector_never_runs_or_rebinds_after_timeout(monkeypatch):
    now = 0
    monkeypatch.setattr(voice, "time", SimpleNamespace(monotonic=lambda: now))
    sent, shown = [], []
    clauses = voice._Clauses(sent.append, shown.append)
    clauses.receive("final", "打开计算器然后")
    for _ in range(6):
        now += 1
        clauses.receive("partial", "打开")
    assert sent == [] and "" in shown
    clauses.receive("final", "打开画图")
    clauses.receive("final", "查看磁盘空间然后")
    now += 2
    clauses.expire()
    assert shown[-1] == "" and sent == ["打开画图"]


def test_new_wake_and_free_dictation_never_inherit_an_incomplete_task():
    sent = []
    clauses = voice._Clauses(sent.append, None)
    for text in ("小助手，打开记事本", "听写查看磁盘空间然后", "请不要打开画图"):
        clauses.receive("final", "打开计算器然后")
        clauses.receive("final", text)
        assert sent[-1] == text


def test_cancelling_stream_discards_pending_fragment(sapi):
    _, _, connection, com, _ = sapi
    cancel = threading.Event()

    def pump():
        ev = connection.call_args.args[1]
        ev.StartStream(1, 0)
        ev.Recognition(1, 0, 0, "查看磁盘空间然后")
        ev.Recognition(1, 1, 0, "写入记事本")

    com.PumpWaitingMessages.side_effect = pump
    voice.listen(cancel, pytest.fail, lambda: None, lambda _: cancel.set())


@pytest.mark.parametrize("issue", ["startup", "device", "cancel", "ready", "bad_final", "timeout", "quit"])
def test_stop_and_device_failure_discard_commands(sapi, monkeypatch, issue):
    engine, _, connection, com, _ = sapi
    cancel = threading.Event()
    ready = Mock()

    def pump():
        ev = connection.call_args.args[1]
        if issue == "quit":
            return 1
        if issue == "timeout":
            return
        ev.StartStream(1, 0)
        if issue == "device":
            ev.EndStream(1, 1, True)
            return
        if issue == "cancel":
            cancel.set()
        if issue == "bad_final":
            ev.Recognition(1, 2, 0, None)
        ev.Recognition(1, 3, 0, "Discard me")

    if issue == "startup":
        engine.CreateRecoContext.return_value.CreateGrammar.return_value.DictationSetState.side_effect = com.com_error(
            "private content"
        )
    if issue == "timeout":
        monkeypatch.setattr(voice, "_START_TIMEOUT", 0)
    if issue == "ready":
        ready.side_effect = cancel.set
    com.PumpWaitingMessages.side_effect = pump
    if issue in ("ready", "cancel"):
        voice.listen(cancel, pytest.fail, ready)
    else:
        with pytest.raises(RuntimeError, match="麦克风|不完整") as error:
            voice.listen(cancel, pytest.fail, ready)
        assert "private content" not in str(error.value)
    assert ready.call_count == int(issue in ("device", "ready"))
    assert engine.State == 3
    connection.return_value.Disconnect.assert_called_once()
    com.CoUninitialize.assert_called_once()


@pytest.mark.skipif(sys.platform != "win32", reason="Windows SAPI")
@pytest.mark.parametrize("workflow", [False, True])
def test_synthetic_multi_utterance_stream(monkeypatch, workflow):
    """One recognizer, multiple commands, no speaker or microphone."""
    from win32com.client.dynamic import Dispatch

    speaker = Dispatch("SAPI.SpVoice")
    choices = speaker.GetVoices("Language=804;Vendor=Microsoft")
    if (
        not choices.Count
        or not Dispatch("SAPI.SpInprocRecognizer").GetRecognizers("Vendor=Microsoft;Language=804").Count
    ):
        pytest.skip("Simplified Chinese speech packs not installed")
    speaker.Voice = choices.Item(0)
    pcm = bytearray()
    lines_to_say = (
        ("查看磁盘空间和内存，生成表格和可视化报告，然后打开报告", "打开计算器然后打开画图", "停止")
        if workflow
        else ("你好世界", "打开记事本", "停止")
    )
    for text in lines_to_say:
        output = Dispatch("SAPI.SpMemoryStream")
        output.Format.Type = 18
        speaker.AudioOutputStream = output
        speaker.Speak(text)
        pcm.extend(output.GetData())
        pcm.extend(bytes(64000))

    def supply(engine):
        audio = Dispatch("SAPI.SpMemoryStream")
        audio.Format.Type = 18
        audio.SetData(bytes(pcm))
        audio.Seek(0, 0)
        engine.AllowAudioInputFormatChangesOnNextSet = False
        engine.AudioInputStream = audio

    monkeypatch.setattr(voice, "_input", supply)
    cancel = threading.Event()
    lines, interim = [], []

    def heard(text):
        lines.append(text)
        if len(lines) == 3:
            cancel.set()

    with ThreadPoolExecutor(1) as pool:
        try:
            pool.submit(voice.listen, cancel, heard, lambda: None, interim.append).result(timeout=15)
        finally:
            cancel.set()
    assert len(lines) == 3 and "停止" in lines[-1] and interim
    if workflow:
        assert [line.replace(" ", "") for line in lines] == [line.replace("，", "") for line in lines_to_say]
    else:
        assert "你好" in lines[0] and "记事本" in lines[1]
