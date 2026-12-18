"""Continuous local dictation on one worker thread, with Windows SAPI.

Only final recognition events go to heard(). Interim text can change as the
user speaks. The application decides which final phrases are commands.
"""

from __future__ import annotations

import re
import sys
import threading
import time
from collections import deque
from collections.abc import Callable

_START_TIMEOUT = 12.0
_DISCONNECTED = "麦克风已断开，请检查输入设备后重新开启语音。"
_UNAVAILABLE = "无法启动本机语音识别，请检查默认麦克风、桌面应用权限和 Windows 语音包。"
_Text = Callable[[str], None]


class _Events:
    """SAPI connection point. Return to Python before invoking UI callbacks."""

    _dispid_to_func_ = {
        1: "StartStream",
        2: "EndStream",
        7: "Recognition",
        8: "Hypothesis",
        11: "FalseRecognition",
        17: "AudioLevel",
    }
    _public_methods_ = list(_dispid_to_func_.values())

    def __init__(self) -> None:
        import pywintypes

        self.CLSID = pywintypes.IID("{7B8FCB42-0E9D-4F00-A048-7B04D6179D3D}")
        self.pending: deque[tuple[str, str]] = deque()
        self.failed = False
        self.ended = False
        self.peak = None

    def AudioLevel(self, stream, position, level):
        # SAPI exposes a meter (0..100). Never retain the samples.
        self.peak = max(self.peak or 0, min(100, int(level)))

    def _query_interface_(self, iid):
        from win32com.server.util import wrap

        if iid == self.CLSID:
            return wrap(self)

    def StartStream(self, stream, position) -> None:
        self.pending.append(("ready", ""))

    def EndStream(self, stream, position, released) -> None:
        self.ended = True

    def _text(self, result, final: bool) -> None:
        from win32com.client.dynamic import Dispatch

        try:
            text = Dispatch(result).PhraseInfo.GetText().strip()
        except Exception:
            # COM cannot propagate a callback error to the worker. Drop
            # pending commands on a bad final. Hypotheses are optional.
            if final:
                self.failed = True
            return
        if final:
            if text:
                self.pending.append(("final", text))
        else:
            self._partial(text)

    def _partial(self, text: str) -> None:
        if self.pending and self.pending[-1][0] == "partial":
            self.pending.pop()
        self.pending.append(("partial", text))

    def Recognition(self, stream, position, kind, result) -> None:
        if int(kind) == 0:  # SRTStandard. Ignore emulated and re-sent results.
            self._text(result, True)

    def Hypothesis(self, stream, position, result) -> None:
        self._text(result, False)

    def FalseRecognition(self, stream, position, result) -> None:
        self._partial("")


def _input(engine) -> None:
    """Bind the Windows default recording device to this private recognizer."""
    from win32com.client.dynamic import Dispatch

    engine.AllowAudioInputFormatChangesOnNextSet = True
    engine.AudioInputStream = Dispatch("SAPI.SpMMAudioIn")


_APPS = ("打开记事本", "打开计算器", "打开画图")
_QUERIES = ("查看磁盘空间", "查看内存", "查看系统版本", "查看磁盘空间和内存", "在终端查看各盘剩余空间")
_EXPORTS = ("生成表格", "生成可视化报告", "生成表格和可视化报告", "生成文档", "写入记事本", "保存到桌面")
_INTERRUPTS = ("停止", "停止任务", "停一下", "取消任务", "关闭语音", "关闭麦克风")
_CONTINUE = ("然后", "接着", "并且", "以及")
_JOIN_SECONDS = 1.2


def _flow_grammar(rule):
    # When a clause can continue, SAPI allows a longer pause before a final.
    # This avoids changing ResponseSpeed for stop and other short commands.
    export, view, launch = rule.AddState(), rule.AddState(), rule.AddState()
    for prefix in ("", "助手", "小助手"):
        for choices, state in ((_QUERIES, export), (_APPS, launch)):
            for text in choices:
                rule.InitialState.AddWordTransition(None, prefix + text)
                rule.InitialState.AddWordTransition(state, prefix + text)
    for action in _APPS:
        launch.AddWordTransition(None, "然后" + action)
    for state in (launch, export, view):
        for control in _INTERRUPTS:
            state.AddWordTransition(None, "然后" + control)
    for text in ("然后打开报告", "并打开报告", "然后打开表格"):
        view.AddWordTransition(None, text)
    for action in _EXPORTS:
        for connector in ("", "然后"):
            export.AddWordTransition(None, connector + action)
            export.AddWordTransition(view, connector + action)


def _command_grammar(context):
    # Keep a short command vocabulary alongside dictation. Mandarin "助手"
    # and "停止" otherwise frequently decode as unrelated homophones.
    commands = context.CreateGrammar(8)
    rule = commands.Rules.Add("FreefallControl", 1 | 32, 1)  # top-level, dynamic
    _flow_grammar(rule)
    phrases = [*_INTERRUPTS, "助手", "小助手"]
    for prefix in ("", "助手", "小助手"):
        for action in (
            "把刚才的结果生成表格",
            "把刚才的结果写入记事本",
            "把刚才的结果生成可视化报告然后打开报告",
            "做一次电脑体检生成表格和可视化报告然后打开报告",
            "看看各个盘符还有多少",
            "做一个排序算法可视化",
            "做一个冒泡排序可视化",
            "做一个插入排序可视化",
            "做一个选择排序可视化",
            "做一个排序算法可视化然后查看磁盘空间",
            "做一个排序算法可视化然后在终端查看各盘剩余空间",
            "打开排序算法可视化",
            "下一页",
            "上一页",
            "向下滚动",
            "向上滚动",
            "点击按钮",
            "停止操作",
        ):
            phrases.append(prefix + action)
    for phrase in phrases:
        rule.InitialState.AddWordTransition(None, phrase)
    commands.Rules.Commit()
    commands.CmdSetRuleState("FreefallControl", 1)
    return commands


class _Clauses:
    """Hold only an explicitly unfinished workflow, never a plain command."""

    def __init__(self, heard: _Text, partial: _Text | None):
        self.heard = heard
        self.partial = partial
        self.prefix = ""
        self.deadline = 0.0
        self.limit = 0.0

    def expire(self):
        if self.prefix and time.monotonic() >= self.deadline:
            self.prefix = ""
            if self.partial:
                self.partial("")

    def receive(self, kind, text):
        self.expire()
        if kind == "partial":
            if self.prefix and text:
                self.deadline = min(self.limit, time.monotonic() + _JOIN_SECONDS)
            if self.partial and (text or not self.prefix):
                self.partial(text)
            return
        # Do not append stop, cancellation, a new wake word or free dictation
        # to a waiting command. Deliver these immediately on their own.
        if self.prefix and text.startswith((*_EXPORTS, *_APPS, "打开报告", "打开表格", *_QUERIES)):
            text = self.prefix + text
        self.prefix = ""
        clean = text.rstrip("。！!，,、 ")
        body = re.sub(r"^小?助手[，、,\s]*", "", clean)
        if body.startswith((*_QUERIES, *_APPS)) and len(clean) <= 500:
            suffix = body.rpartition("然后")[-1]
            if suffix in _INTERRUPTS:
                self.heard(suffix)
                return
            if clean.endswith(_CONTINUE):
                self.prefix = clean
                now = time.monotonic()
                self.deadline = now + _JOIN_SECONDS
                self.limit = now + 6
                if self.partial:
                    self.partial(clean)
                return
        self.heard(text)


def _listen(cancel: threading.Event, heard: _Text, ready: Callable[[], None], partial: _Text | None, level) -> None:
    import pythoncom
    import win32event
    from win32com.client.connect import SimpleConnection
    from win32com.client.dynamic import Dispatch

    engine = Dispatch("SAPI.SpInprocRecognizer")
    choices = engine.GetRecognizers("Vendor=Microsoft", "Language=804")
    if not choices.Count:
        raise RuntimeError("请在 Windows 语言选项中安装语音识别组件。")
    engine.Recognizer = choices.Item(0)
    engine.SetPropertyNumber("AdaptationOn", 0)
    engine.SetPropertyNumber("PersistedBackgroundAdaptation", 0)
    if cancel.is_set():
        return
    connection = None
    try:
        _input(engine)
        # A command rule can activate the recognizer immediately. Do not
        # consume the first utterance before dictation is also available.
        engine.State = 0  # SRSInactive
        if cancel.is_set():
            return
        context = engine.CreateRecoContext()
        context.RetainedAudio = 0
        # SREStreamStart | SREStreamEnd | SRERecognition, optional
        # SREHypothesis | SREFalseRecognition to refresh the interim label.
        context.EventInterests = 16384 | 1 | 16 | ((32 | 512) if partial is not None else 0)
        if level is not None:
            context.EventInterests |= 1 << 16
        events = _Events()
        connection = SimpleConnection(context, events)
        # Retain the COM object for the lifetime of the recognition context.
        try:
            _commands = _command_grammar(context)
        except pythoncom.com_error:
            # Recognizers without dynamic rules can still run dictation.
            _commands = None
        grammar = context.CreateGrammar()
        grammar.DictationLoad()
        if cancel.is_set():
            return
        grammar.DictationSetState(1)
        engine.State = 1  # SRSActive
        deadline = time.monotonic() + _START_TIMEOUT
        started = False
        clauses = _Clauses(heard, partial)
        while not cancel.is_set():
            # Wake immediately on SAPI events. The timeout bounds the delay
            # before noticing cancellation while the input device is silent.
            win32event.MsgWaitForMultipleObjects((), False, 50, win32event.QS_ALLINPUT)
            if cancel.is_set():
                return
            if pythoncom.PumpWaitingMessages() == 1:
                raise RuntimeError(_DISCONNECTED)
            if events.failed:
                raise RuntimeError("本机识别结果不完整，请重新开启语音。")
            while events.pending and not cancel.is_set():
                kind, text = events.pending.popleft()
                if kind == "ready" and not started:
                    started = True
                    ready()
                elif started and kind in ("partial", "final"):
                    clauses.receive(kind, text)
            if cancel.is_set():
                return
            clauses.expire()
            if started and level is not None and events.peak is not None:
                level(events.peak)
                events.peak = None
            if events.ended:
                raise RuntimeError(_DISCONNECTED)
            if not started and time.monotonic() >= deadline:
                raise RuntimeError(_UNAVAILABLE)
    finally:
        try:
            engine.State = 3  # SRSInactiveWithPurge
        finally:
            if connection is not None:
                connection.Disconnect()


def listen(
    cancel: threading.Event,
    heard: _Text,
    ready: Callable[[], None],
    partial: _Text | None = None,
    level: Callable[[int], None] | None = None,
) -> None:
    """Run until cancelled. Callbacks run on this thread and should enqueue work.

    A device error ends the session. Reconnect only after a new explicit start.
    """
    if cancel.is_set():
        return
    if sys.platform != "win32":
        raise RuntimeError("连续语音需要 Windows。")
    try:
        import pythoncom
    except ImportError as exc:
        raise RuntimeError("连续语音需要安装 pywin32。") from exc
    try:
        pythoncom.CoInitializeEx(pythoncom.COINIT_APARTMENTTHREADED)
        try:
            _listen(cancel, heard, ready, partial, level)
        finally:
            pythoncom.CoUninitialize()
    except pythoncom.com_error:
        if not cancel.is_set():
            raise RuntimeError(_UNAVAILABLE) from None
