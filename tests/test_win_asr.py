"""Synthetic PCM only. No live microphone, desktop operations or downloads."""

import sys
import threading
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from freefall import win_asr as asr


def _block(value=0, rate=16_000):
    return value.to_bytes(2, "little", signed=True) * (rate * 30 // 1000)


def _feed(phrases, blocks, *, live=lambda: True, caught_up=True):
    for block in blocks:
        phrases.feed(block, live, caught_up)


def test_pauses_and_previews_never_trigger_an_early_action():
    final, partial = [], []
    decode = Mock(side_effect=["打开", "打开记事本，然后读一下内容"])
    phrases = asr._Phrases(decode, final.append, partial.append)
    _feed(phrases, [_block()] * 7 + [_block(1500)] * 10 + [_block()] * 14 + [_block(1200)] * 9)
    assert final == [] and partial == ["…", "打开"]
    _feed(phrases, [_block()] * 24, caught_up=False)
    assert final == ["打开记事本，然后读一下内容"]
    assert decode.call_count == 2 and _block(1200) in decode.call_args.args[0]


def test_partial_stop_can_interrupt_before_silence_and_close_cannot_run_a_queued_final():
    final, partial = [], []
    live = threading.Event()
    live.set()
    phrases = asr._Phrases(lambda _: "停止", final.append, partial.append)
    _feed(phrases, [_block()] * 7 + [_block(1500)] * 11 + [_block()] * 12, live=live.is_set)
    assert final == [] and partial == ["…", "停止"]
    live.clear()
    _feed(phrases, [_block()] * 20, live=live.is_set)
    assert not final


def test_two_separate_queries_and_unfinished_connector():
    final = []
    decode = Mock(side_effect=["查看磁盘空间然后", "生成表格", "关闭语音"])
    phrases = asr._Phrases(decode, final.append, None)
    _feed(phrases, [_block()] * 8 + ([_block(1000)] * 12 + [_block()] * 25) * 3)
    assert final == ["查看磁盘空间然后生成表格", "关闭语音"]


def test_initial_background_noise_is_not_a_command_and_quiet_phrases_are_preserved():
    final, partial = [], []
    decode = Mock(side_effect=["", "你好"])
    phrases = asr._Phrases(decode, final.append, partial.append)
    _feed(phrases, [_block(350)] * 50)
    assert not final and not partial
    _feed(phrases, ([_block(800)] * 12 + [_block(350)] * 25) * 2, caught_up=False)
    assert final == ["你好"] and partial == ["…", "", "…"]


def test_overlong_audio_does_not_execute_the_prefix():
    phrases = asr._Phrases(pytest.fail, pytest.fail, None)
    with pytest.raises(RuntimeError, match="30 秒"):
        _feed(phrases, [_block()] * 8 + [_block(5000)] * 1000)


@pytest.fixture
def device(monkeypatch):
    """An in-memory PortAudio stream. Only emit a block when the loop polls it."""
    sd = SimpleNamespace(
        PortAudioError=type("PortAudioError", (Exception,), {}),
        CallbackAbort=type("CallbackAbort", (Exception,), {}),
        check_input_settings=Mock(),
        query_devices=Mock(return_value={"default_samplerate": 48000}),
        closed=False,
        fault="",
    )

    class Stream:
        def __init__(self, *, samplerate, channels, dtype, blocksize, callback):
            assert channels == 1 and dtype == "int16" and blocksize == samplerate * 30 // 1000
            self.count = blocksize
            self.callback = callback
            self.audio = iter(
                [_block(0, samplerate)] * 8 + [_block(2500, samplerate)] * 15 + [_block(0, samplerate)] * 40
            )

        def __enter__(self):
            if sd.fault == "device":
                raise sd.PortAudioError("private device name")
            return self

        def __exit__(self, *args):
            sd.closed = True

        @property
        def active(self):
            if sd.fault == "disconnected":
                return False
            if sd.fault == "stall":
                return True
            try:
                for _ in range(65 if sd.fault == "overflow" else 1):
                    data = bytes(self.count * 2) if sd.fault == "overflow" else next(self.audio, None)
                    if data is not None:
                        self.callback(data, self.count + int(sd.fault == "gap"), None, sd.fault == "status")
            except sd.CallbackAbort:
                return False
            return True

    sd.RawInputStream = Mock(side_effect=Stream)
    monkeypatch.setitem(sys.modules, "sounddevice", sd)
    sd.decoder = Mock(return_value="打开计算器")
    monkeypatch.setattr(asr, "_decoder", Mock(return_value=sd.decoder))
    return sd


@pytest.mark.parametrize("native", [True, False])
def test_device_session_resamples_and_releases_the_stream(device, native):
    if native:
        device.check_input_settings.side_effect = device.PortAudioError
    cancel = threading.Event()
    results, levels = [], []

    def heard(text):
        results.append(text)
        cancel.set()

    asr.listen(cancel, heard, lambda: results.append("ready"), level=levels.append)
    assert results == ["ready", "打开计算器"] and device.closed
    assert min(levels) == 0 and 0 < max(levels) <= 100
    assert device.query_devices.called == native
    assert device.decoder.call_args.args[0].count(_block(2500)) == 15


@pytest.mark.parametrize("stage", ["before", "loading", "checked", "ready", "level", "decoding"])
def test_cancel_suppresses_finals_even_during_decode(device, stage):
    cancel = threading.Event()
    if stage == "before":
        cancel.set()
    if stage == "loading":
        asr._decoder.side_effect = lambda _: cancel.set()
    if stage == "checked":
        device.check_input_settings.side_effect = lambda **kwargs: cancel.set()
    if stage == "decoding":
        device.decoder.side_effect = lambda _: cancel.set() or "打开计算器"
    asr.listen(
        cancel,
        pytest.fail,
        cancel.set if stage == "ready" else lambda: None,
        level=(lambda level: cancel.set()) if stage == "level" else None,
    )
    assert device.closed == (stage in {"ready", "level", "decoding"})
    assert device.RawInputStream.called == device.closed


@pytest.mark.parametrize("fault", ["device", "gap", "overflow", "disconnected", "status", "stall"])
def test_device_failures_discard_audio(monkeypatch, device, fault):
    device.fault = fault
    if fault == "stall":
        monkeypatch.setattr(asr, "time", SimpleNamespace(monotonic=Mock(side_effect=[0, 10])))
    with pytest.raises(RuntimeError, match="麦克风") as error:
        asr.listen(threading.Event(), pytest.fail, pytest.fail)
    assert "private" not in str(error.value)
    assert device.closed == (fault != "device")
    device.decoder.assert_not_called()


def test_invalid_model_is_rejected_before_import_or_recording(tmp_path, monkeypatch):
    monkeypatch.setitem(sys.modules, "sherpa_onnx", None)
    with pytest.raises(RuntimeError, match="--asr"):
        asr.Decoder(tmp_path)
    monkeypatch.setattr(asr.win_asr_install, "verified", lambda _: True)
    with pytest.raises(RuntimeError, match="--asr"):
        asr.Decoder(tmp_path)


def test_offline_recognizer_settings_and_fresh_streams(monkeypatch, tmp_path):
    # The default developer environment has no optional ASR dependencies.
    monkeypatch.setattr(asr.win_asr_install, "verified", lambda _: True)
    constructor = Mock()
    monkeypatch.setitem(
        sys.modules, "sherpa_onnx", SimpleNamespace(OfflineRecognizer=SimpleNamespace(from_sense_voice=constructor))
    )
    frames = Mock(size=480 * 6)
    frames.__getitem__ = Mock(return_value=frames)
    frames.__truediv__ = Mock(return_value=frames)
    frames.__pow__ = Mock(return_value=frames)
    frames.astype.return_value = frames
    frames.reshape.return_value = frames
    energy = Mock(size=5)
    energy.max.return_value = 1
    energy.min.return_value = 0.1
    energy.__ge__ = Mock(return_value=True)
    energy.__getitem__ = Mock(return_value=energy)
    np = Mock()
    np.frombuffer.return_value = frames
    np.mean.return_value = energy
    monkeypatch.setitem(sys.modules, "numpy", np)
    ready = constructor.return_value
    results = [
        ("<|Speech|>", "请把 Hello World 翻译成中文。"),
        ("<|Speech|>", "今天 10 点开会吗？"),
        ("<|Music|>", "打开计算器。"),
        ("", "，。"),
    ]
    streams = [Mock(result=SimpleNamespace(event=e, text=t)) for e, t in results]
    ready.create_stream.side_effect = streams
    asr._decoder.cache_clear()
    try:
        pcm = _block(1200) * 6
        assert asr.recognize(tmp_path, pcm) == "请把 Hello World 翻译成中文"
        assert asr.recognize(tmp_path, pcm) == "今天 10 点开会吗？"
        assert asr.recognize(tmp_path, pcm) == asr.recognize(tmp_path, pcm) == ""
        assert constructor.call_count == 1 and ready.decode_stream.call_count == 4
        assert constructor.call_args.kwargs["language"] == "auto" and constructor.call_args.kwargs["use_itn"]
        for stream in streams:
            stream.accept_waveform.assert_called_once_with(16_000, frames)
        assert asr.recognize(tmp_path, bytes(32000)) == asr.recognize(tmp_path, b"") == ""
        energy.max.return_value = 0
        assert asr.recognize(tmp_path, pcm) == ""
        with pytest.raises(ValueError, match="30 秒"):
            asr.recognize(tmp_path, bytes(asr._MAX_BYTES + 1))
        with pytest.raises(ValueError, match="录音"):
            asr.recognize(tmp_path, b"x")
        energy.max.return_value = 1
        ready.create_stream.side_effect = RuntimeError("private")
        with pytest.raises(RuntimeError, match="识别失败"):
            asr.recognize(tmp_path, pcm)
    finally:
        asr._decoder.cache_clear()
