"""Local SenseVoiceSmall dictation. No recording files or network requests.

The PortAudio callback only copies a bounded block. The listener thread owns
segmentation and decoding. Only a complete, uninterrupted phrase can be sent
to the command handler. Partial hypotheses are for display and interruption.
"""

from __future__ import annotations

import os
import queue
import threading
import time
from collections import deque
from collections.abc import Callable
from functools import lru_cache
from pathlib import Path

from . import win_asr_install
from .audio.sources import resample
from .audio.vad import EnergyVAD, rms_dbfs

_RATE = 16_000
_BLOCK_MS = 30
_HANGOVER_MS = 720
_TRIM_BYTES = _HANGOVER_MS * _RATE // 1000  # half the hangover, in PCM16 bytes
_MAX_SECONDS = 30
_MAX_BYTES = _MAX_SECONDS * _RATE * 2
_DEVICE = "未收到完整录音，请检查默认麦克风、输入音量和 Windows 麦克风权限，再开启语音。"
_INSTALL = "本机增强语音组件不可用，请重新运行 Install.cmd --asr。"
_TOO_LONG = "这句话超过 30 秒，已丢弃整段录音。请重新开启语音，分两句说。"
_Text = Callable[[str], None]
_TextDecoder = Callable[[bytes], str]


class Decoder:
    """Reuse the model, creating a fresh native stream for every hypothesis."""

    def __init__(self, model_dir: Path | None = None):
        directory = Path(model_dir) if model_dir is not None else win_asr_install.DIRECTORY
        if not win_asr_install.verified(directory):
            raise RuntimeError(_INSTALL)
        try:
            import numpy
            import sherpa_onnx

            self._numpy = numpy
            self._model = sherpa_onnx.OfflineRecognizer.from_sense_voice(
                model=str(directory / "model.int8.onnx"),
                tokens=str(directory / "tokens.txt"),
                num_threads=min(3, os.cpu_count() or 1),
                provider="cpu",
                language="auto",
                use_itn=True,
            )
        except Exception as exc:
            raise RuntimeError(_INSTALL) from exc
        self._lock = threading.Lock()

    def __call__(self, pcm: bytes) -> str:
        """Transcribe bounded mono PCM16LE at 16 kHz."""
        if len(pcm) > _MAX_BYTES:
            raise ValueError(_TOO_LONG)
        if len(pcm) % 2:
            raise ValueError(_DEVICE)
        if len(pcm) < 3200 or not any(pcm):
            return ""
        np = self._numpy
        samples = np.frombuffer(pcm, dtype="<i2").astype(np.float32) / 32768.0
        # Reject silence, DC and unmodulated noise before the decoder can
        # hallucinate a transcript for them. Use 30 ms RMS windows.
        frames = samples[: samples.size // 480 * 480].reshape(-1, 480)
        energy = np.mean(frames**2, axis=1)
        peak = energy.max()
        audible = energy[energy >= peak / 100]
        if peak < 1e-6 or audible.size < 3 or peak < 2 * audible.min():
            return ""
        # Endpoint detection needs a long pause. Keep only 150 ms of quiet
        # context at either edge for longer dictation. Preserve inner pauses.
        if samples.size > 3 * _RATE:
            indices = np.flatnonzero(np.abs(samples) > 120 / 32768)
            if indices.size:
                margin = _RATE * 150 // 1000
                samples = samples[max(0, int(indices[0]) - margin) : int(indices[-1]) + margin]
        try:
            with self._lock:
                stream = self._model.create_stream()
                stream.accept_waveform(_RATE, samples)
                self._model.decode_stream(stream)
                result = stream.result
                if result.event not in ("", "<|Speech|>"):
                    return ""
                text = result.text.strip()
        except Exception as exc:
            raise RuntimeError("本机增强语音识别失败，请重新开启语音。") from exc
        # Preserve case, spaces, questions, numbers, and punctuation inside
        # the utterance. Terminal punctuation is inserted by the recognizer.
        return text.rstrip("。.!！").strip() if any(c.isalnum() for c in text) else ""


@lru_cache(maxsize=1)
def _decoder(model_dir: Path | None) -> Decoder:
    return Decoder(model_dir)


def recognize(model_dir: Path | None, pcm: bytes) -> str:
    """Transcribe a single in-memory utterance without opening an audio device."""
    return _decoder(model_dir)(pcm)


class _Phrases:
    """Hold brief pauses inside a sentence and guard against a clipped command."""

    def __init__(self, decode: _TextDecoder, heard: _Text, partial: _Text | None):
        from .win_listen import _Clauses

        self.decode = decode
        self.clauses = _Clauses(heard, partial)
        self.preview = partial is not None
        self.vad = EnergyVAD(
            min_db=-50, margin_db=4, start_ms=60, hangover_ms=_HANGOVER_MS, max_utterance_s=_MAX_SECONDS
        )
        self.initial: deque[bytes] = deque()
        self.elapsed = 0.0
        self.next_preview = 0.0

    def feed(self, pcm: bytes, live: Callable[[], bool], caught_up: bool) -> None:
        # Keep the first 180 ms in the pre-roll. If the room is already
        # noisy, start above the fan/hum instead of transcribing it forever.
        if self.elapsed == 0:
            self.initial.append(pcm)
            if len(self.initial) < 6:
                return
            levels = [rms_dbfs(frame) for frame in self.initial]
            if max(levels) - min(levels) < 5:
                self.vad.noise_db = min(-30.0, min(levels))
            while self.initial and live():
                self._feed(self.initial.popleft(), live, caught_up)
            return
        self._feed(pcm, live, caught_up)

    def _feed(self, pcm: bytes, live: Callable[[], bool], caught_up: bool) -> None:
        self.clauses.expire()
        self.elapsed += len(pcm) / (2 * _RATE)
        for event in self.vad.feed(pcm, emit_speech=False):
            if event.kind == "start":
                # Bind to the window and the cancellation epoch at speech
                # onset. Decoding the first words may take another second.
                self.clauses.receive("partial", "…")
                self.next_preview = event.t + 0.54
            elif event.kind == "end":
                self.next_preview = 0.0
                if len(event.pcm) >= _MAX_BYTES:
                    raise RuntimeError(_TOO_LONG)
                # Keep the full pause for endpointing. Excess silence in the
                # decoder itself can cause repeated syllables in short words.
                audio = event.pcm
                if len(audio) <= 3 * _RATE * 2 and rms_dbfs(audio[-_TRIM_BYTES:]) < self.vad.min_db:
                    audio = audio[:-_TRIM_BYTES]
                text = self.decode(audio)
                if live():
                    self.clauses.receive("final" if text else "partial", text)
        if self.preview and self.next_preview and self.elapsed >= self.next_preview and caught_up and live():
            utterance = self.vad.utterance()
            # A short command such as 停止 can interrupt during its first
            # preview. Bound CPU use on long sentences and under load.
            self.next_preview = self.elapsed + min(3.0, 0.85 + len(utterance) / (2 * _RATE) / 5)
            text = self.decode(utterance)
            if text and live():
                self.clauses.receive("partial", text)


def listen(
    cancel: threading.Event,
    heard: _Text,
    ready: Callable[[], None],
    partial: _Text | None = None,
    level: Callable[[int], None] | None = None,
    *,
    model_dir: Path | None = None,
) -> None:
    """Run a local session until cancelled. A gap discards the entire phrase."""
    if cancel.is_set():
        return
    decoder = _decoder(model_dir)
    if cancel.is_set():
        return
    try:
        import sounddevice as sd
    except (OSError, ImportError) as exc:
        raise RuntimeError(_INSTALL) from exc

    blocks: queue.Queue[bytes] = queue.Queue(maxsize=64)
    failed = threading.Event()
    rate = _RATE
    try:
        try:
            sd.check_input_settings(channels=1, dtype="int16", samplerate=rate)
        except sd.PortAudioError:
            rate = int(sd.query_devices(kind="input")["default_samplerate"])
        frames = rate * _BLOCK_MS // 1000

        def collect(data, count, timing, status):
            if cancel.is_set():
                raise sd.CallbackAbort
            if status or count != frames or len(data) != 2 * frames:
                failed.set()
                raise sd.CallbackAbort
            try:
                blocks.put_nowait(bytes(data))
            except queue.Full:
                failed.set()
                raise sd.CallbackAbort from None

        if cancel.is_set():
            return
        phrases = _Phrases(decoder, heard, partial)
        with sd.RawInputStream(
            samplerate=rate, blocksize=frames, channels=1, dtype="int16", callback=collect
        ) as stream:

            def live():
                if cancel.is_set():
                    return False
                if failed.is_set() or not stream.active:
                    raise RuntimeError(_DEVICE)
                return True

            started = False
            last = time.monotonic()
            while live():
                try:
                    block = blocks.get(timeout=0.05)
                except queue.Empty:
                    if time.monotonic() - last > 3:
                        raise RuntimeError(_DEVICE) from None
                    continue
                last = time.monotonic()
                if not started:
                    started = True
                    ready()
                if not live():
                    return
                pcm = resample(block, rate, _RATE)
                if level is not None:
                    level(max(0, min(100, int((rms_dbfs(pcm) + 60) * 2))))
                if live():
                    phrases.feed(pcm, live, blocks.qsize() < 3)
    except (sd.PortAudioError, OSError) as exc:
        if not cancel.is_set():
            raise RuntimeError(_DEVICE) from exc
