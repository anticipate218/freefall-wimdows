"""One hands-free session. No Tk objects, microphone buffers or saved transcripts."""

from __future__ import annotations

import queue
import re
import threading
import time
from dataclasses import dataclass, field, replace
from urllib.parse import urlsplit

from . import (
    instant,
    win_assistant,
    win_bridge,
    win_dialog,
    win_listen,
    win_observe,
    win_say,
    win_targets,
    win_tasks,
    win_write,
    win_flow,
    win_workflow,
)
from .config import Config
from .win_profiles import Profile
from .decide.local import risky
from .redact import redact

Target = tuple[str, str]
_WAKE = re.compile(r"^(?:你\s*好[，,、\s]*)?(?:助\s*手|小\s*助\s*手|free\s*fall\b)[，,、。！!\s]*", re.I)
_STOP = {
    "停",
    "停止",
    "停下",
    "停一下",
    "停止操作",
    "停止任务",
    "取消",
    "取消任务",
    "先停一下",
    "先停下",
    "停下来",
    "别动了",
    "不要继续了",
    "stop",
    "cancel",
}
_OFF = {
    "关闭麦克风",
    "关闭语音",
    "停止监听",
    "暂停监听",
    "暂停语音",
    "停止聆听",
    "休息一下",
    "关掉麦克风",
    "关麦",
    "关掉语音",
}
_SHORT = {
    "向下滚动": "scroll down",
    "往下滚动": "scroll down",
    "向上滚动": "scroll up",
    "往上滚动": "scroll up",
    "向下翻页": "page down",
    "下一页": "page down",
    "向上翻页": "page up",
    "上一页": "page up",
    "向下翻一页": "page down",
    "向上翻一页": "page up",
    "向下滚动一点": "scroll down 1",
    "向上滚动一点": "scroll up 1",
    "翻到顶部": "press home",
    "翻到底部": "press end",
}
_QUESTION = re.compile(
    r"^(?:看一下|看看|读一下|读出|解释|描述|告诉我|总结|识别|这是什么|这里|哪里|怎么|如何|为什么|请问|what\b|how\b|describe\b|read\b)",
    re.I,
)


def words(text: str) -> str:
    return re.sub(r"\s+", "", text).casefold().strip("。.!！,，、？?")


def fast_line(text: str) -> str | None:
    """A deliberately small vocabulary checked by the normal instant parser and gate."""
    if instant.windows_field(text) or instant.windows_button(text):
        return text
    line = _SHORT.get(words(text))
    if line is None:
        m = re.fullmatch(r"(?:请)?(?:听写|输入文字|输入文本)[。，,、：:\s]*(.+)", text)
        if m and not any(c in m[1] for c in '"\\\r\n') and m[1].strip():
            line = 'type "' + m[1].strip() + '"'
    if line:
        intent = instant.match(line, platform="windows")
        if intent and intent.kind in ("scroll", "press", "type"):
            return line
    return None


@dataclass(frozen=True)
class Options:
    provider: str | Profile = "local"
    pinned: Target | None = None
    wake: bool = True
    speak: bool = False
    readonly: bool = False
    route: tuple[str, str] | None = None
    previous: tuple[tuple[str, str], ...] = field(default=(), repr=False, compare=False)
    focus: win_targets.CompanionFocus | None = field(default=None, repr=False)
    screen: bool = False
    enhanced: bool = False

    def foreground(self):
        return self.focus.current() if self.focus else win_targets.foreground_target()

    def matches(self, target):
        return self.focus.current() == target if self.focus else win_targets.matches_foreground(*target)


def route(provider: str | Profile) -> tuple[str, str] | None:
    if provider == "local":
        return None
    cfg = win_assistant.configuration(provider, threading.Event(), lambda _: None)
    vendor, model = cfg.provider.split(":", 1)
    url = cfg.base_url(vendor)
    if not model.isprintable() or not urlsplit(url).hostname:
        raise ValueError("请检查模型名和服务地址。")
    return url, model


def independent(text: str) -> bool:
    if flow := win_flow.plan(text):
        return not flow.foreground
    return bool(
        win_tasks.plan(text)
        or win_targets.parse_launch(text)
        or win_write.requested(text)
        or win_dialog.requested(text)
    )


def local_command(text: str, readonly: bool) -> bool:
    if flow := win_flow.plan(text):
        return not flow.model or all(
            s.action not in {"read", "act", "write", "compose"} or (s.action == "act" and fast_line(s.value))
            for s in flow.steps
        )
    return bool(win_tasks.plan(text) or win_targets.parse_launch(text) or (not readonly and fast_line(text)))


def execute(text, options: Options, target: Target | None, cancel, progress) -> str:
    """Route whole tasks first. Each GUI action still runs in a single-process scope."""
    if cancel.is_set():
        raise InterruptedError
    if flow := win_flow.plan(text):
        result = win_workflow.run(flow, options, target, cancel, progress, _application, options.previous)
        return _Reply(result.text, result.sections)
    plan = win_tasks.plan(text)
    if plan:
        if options.pinned or (options.readonly and plan.writes):
            raise ValueError("请切换到跟随前台应用。创建作品还需要关闭只读模式。")
        result = win_tasks.run(plan, cancel, progress)
        if plan.query and not plan.lesson:
            name = {"disk": "磁盘空间", "version": "系统版本", "memory": "物理内存"}[plan.query.partition(":")[0]]
            return _Reply(result, ((name, result.split("\nPowerShell ·")[0]),))
        return result
    if win_write.requested(text):
        return win_write.create(text, options, cancel, progress)
    launch = win_targets.parse_launch(text)
    if launch:
        if options.readonly or options.pinned:
            raise ValueError("打开应用需要使用「跟随前台」和「语音控制」。")
        progress("正在打开应用…")
        return "已打开 " + win_targets.launch(launch, cancel)
    if win_dialog.requested(text, has_target=bool(target)):
        answer = win_dialog.answer(text, options, cancel, progress)
        return _Reply(answer, ((win_dialog.LABEL, answer[:3000]),))
    return _application(text, options, target, cancel, progress)


class _Reply(str):
    """Keep structured results in memory without exposing them in event logs."""

    def __new__(cls, text, sections):
        instance = super().__new__(cls, text)
        instance.sections = sections
        return instance


def _application(text, options, target, cancel, progress):
    if risky(text):
        raise ValueError("这项操作需要你手动确认，请在应用中完成。")
    question = bool(
        _QUESTION.match(text) or text.endswith(("？", "?", "吗", "吗。")) or win_dialog.visual_question(text)
    )
    if (
        options.screen
        and not options.pinned
        and question
        and win_dialog.explicit_visual(text)
        and (not target or win_observe.whole_screen(text))
    ):
        return win_observe.read(text, options, cancel, progress)
    if not target:
        if question:
            raise ValueError("没有可单独读取的窗口。可开启「允许读屏」，或说「读一下记事本里的内容」。")
        raise ValueError("没找到可以操作的窗口。请直接说应用名和动作，例如「在记事本里向下滚动」。")
    name, instance = target

    def current():
        return options.pinned == target if options.pinned else options.matches(target)

    def check():
        if cancel.is_set():
            raise InterruptedError
        if not current():
            raise RuntimeError("前台应用已变化，请重新说指令。")

    check()
    read = options.readonly or question
    short = None if read else fast_line(text)
    if short:
        if options.provider != "local" and route(options.provider) != options.route:
            raise ValueError("模型服务配置已变化，请重新开启语音。")
        # A miss in Session.start must fail closed, never fall back to a network model.
        cfg = Config(provider=instant.WINDOWS_INSTANT, decider="local", app_notes=False, log_sessions=False)
        cfg.data_dir = str(win_assistant.ROOT / ".scratch" / "assistant")
        cfg.runs_dir = cfg.data_dir + "/runs"
    else:
        cfg = win_assistant.configuration(options.provider, cancel, progress)
        if options.provider != "local":
            vendor, model = cfg.provider.split(":", 1)
            if (cfg.base_url(vendor), model) != options.route:
                raise ValueError("模型服务配置已变化，请重新开启语音。")
    check()
    if read:
        import asyncio

        image = win_bridge.capture_app(name, cancel, progress)
        if image.info.get("freefall_instance") != instance:
            raise RuntimeError("应用实例已变化，请重新选择。")
        check()
        raw = asyncio.run(win_assistant._inference(cfg, image, text, cancel, progress))
        return win_assistant._parse(raw, image.size)[0]
    result = win_bridge.run_background(
        name, short or text, cfg, cancel, progress, instance=instance, in_scope=None if options.pinned else current
    )
    receipt, _, reply = result.partition("\n\n模型回复\n")
    first = receipt.splitlines()[0]
    if short:
        first = first.replace("scroll", "滚动")
    if reply and not reply.startswith("instant:"):
        return first + "\n" + reply
    return first


class VoiceSession:
    """Keep recognition alive during inference so stop never waits behind a model call."""

    def __init__(self, options: Options):
        self.options = options
        self.events: queue.SimpleQueue[tuple[str, str]] = queue.SimpleQueue()
        self.closed = threading.Event()
        self._lock = threading.Lock()
        self._job: threading.Event | None = None
        self._listener = threading.Thread(target=self._listen, daemon=True)
        self._armed_until = 0.0
        self._mute_until = 0.0
        self._first_target: Target | None = None
        self._heard_partial = False
        self._epoch = 0
        self._phrase_epoch = 0
        self._discard = False
        self.started = self.elapsed = 0.0
        self.level: int | None = None
        self._previous = ()

    def notify_ui(self, kind, text=""):
        if kind == "task":
            self.started = time.monotonic()
        elif kind == "idle":
            self.elapsed = time.monotonic() - self.started
        self.events.put((kind, text))

    def start(self):
        self._listener.start()

    def submit(self, text: str):
        """Typed instructions share the voice worker. Never guess the window behind the card."""
        text = text.strip()
        if not text or len(text) > 500 or not text.isprintable():
            raise ValueError("请用 1 至 500 个字符描述一项任务。")
        if words(text) in _STOP | _OFF:
            self.stop(close=words(text) in _OFF)
            return
        target = None
        if not independent(text):
            target = self.options.pinned
            if not target and self.options.focus and win_dialog.visual_question(text):
                target = self.options.foreground()
        with self._lock:
            if self._job or self.closed.is_set():
                raise RuntimeError("请先停止当前任务，或等待完成。")
            self._epoch += 1
            self._armed_until = 0
            cancel = self._job = threading.Event()
        self.notify_ui("task", text)
        threading.Thread(target=self._work, args=(cancel, text, target), daemon=True).start()

    def write(self, text: str):
        """Run a typed document request without ever opening a microphone or a window target."""
        with self._lock:
            if self._job or self.closed.is_set() or self._listener.is_alive():
                raise RuntimeError("请等待当前任务结束。")
            cancel = self._job = threading.Event()
        self.notify_ui("task", text)
        threading.Thread(target=self._work, args=(cancel, text, None), kwargs={"writing": True}, daemon=True).start()

    def alive(self):
        with self._lock:
            return self._listener.is_alive() or self._job is not None

    def stop(self, *, close=False):
        with self._lock:
            self._epoch += 1
            self._armed_until = 0.0
            if close:
                self.closed.set()
                self._previous = ()
            if self._job:
                self._job.set()
            if not close:
                self.notify_ui("stopped", "正在停止…" if self._job else "已停止。")

    def _listen(self):
        try:
            engine = win_listen
            if self.options.enhanced:
                from . import win_asr

                engine = win_asr
            engine.listen(self.closed, self.heard, lambda: self.notify_ui("ready"), self.partial, self._level)
        except Exception as exc:
            if not self.closed.is_set():
                self.notify_ui("device", redact(str(exc))[:180] or "语音设备不可用。")
        finally:
            self.level = 0
            self.stop(close=True)
            self.notify_ui("off")

    def _level(self, value):
        self.level = value

    def partial(self, text):
        if self.closed.is_set():
            return
        if not text:
            self._heard_partial = False
            self._first_target = None
            return
        if not self._heard_partial:
            self._heard_partial = True
            with self._lock:
                self._phrase_epoch = self._epoch
                self._discard = self._job is not None or time.monotonic() < self._mute_until
            if not self._discard:
                self._first_target = self.options.pinned or self.options.foreground()
        if words(_WAKE.sub("", text)) in _STOP | _OFF:
            self._discard = True
            with self._lock:
                if self._job:
                    self._job.set()
            return
        if not self._discard and self._phrase_epoch == self._epoch:
            if not self.options.wake or _WAKE.match(text) or time.monotonic() < self._armed_until:
                self.notify_ui("partial", text[:120])

    def heard(self, text):
        epoch = self._phrase_epoch if self._heard_partial else self._epoch
        had_partial, first = self._heard_partial, self._first_target
        self._heard_partial, self._first_target = False, None
        text = text.strip()
        if self.closed.is_set() or not text:
            return
        body, woke = _WAKE.subn("", text, count=1)
        control = words(body)
        if control in _OFF | _STOP:
            self.stop(close=control in _OFF)
            return
        now = time.monotonic()
        with self._lock:
            if self._job or now < self._mute_until or self.closed.is_set() or epoch != self._epoch:
                return
            if had_partial and self._discard:
                return
            if self.options.wake and not woke and now >= self._armed_until:
                return
            self._armed_until = 0.0
            if not control:
                if woke:
                    self._armed_until = now + 7
                    self.notify_ui("armed", "我在，7 秒内说出指令。")
                return
            if len(body) > 500 or not body.isprintable():
                self.notify_ui("error", "请使用简短的单句指令。")
                return
        standalone = independent(body)
        target = None if standalone else (self.options.pinned or self.options.foreground())
        if not standalone and had_partial and target != first:
            self.notify_ui("error", "说话期间切换了应用，请重说一次。")
            return
        cancel = threading.Event()
        with self._lock:
            if self.closed.is_set() or self._job or epoch != self._epoch:
                return
            self._job = cancel
        if self.options.focus:
            self.notify_ui("transcript", body)
        self.notify_ui("task", f"{target[0] if target else 'Windows'}  ·  {body}")
        threading.Thread(target=self._work, args=(cancel, body, target), daemon=True).start()

    def _work(self, cancel, body, target, *, writing=False):
        stopped = "本次操作已停止。已完成的步骤不会撤销。"

        def progress(text):
            if not cancel.is_set():
                self.notify_ui("progress", text)

        try:
            result = (
                win_write.create(body, self.options, cancel, progress)
                if writing
                else execute(body, replace(self.options, previous=self._previous), target, cancel, progress)
            )
            with self._lock:
                if cancel.is_set() or self.closed.is_set():
                    return
                if self._listener.is_alive():
                    self._previous = getattr(result, "sections", (("上次结果", str(result)[:16000]),))
                self.notify_ui("result", str(result))
            if self.options.speak:
                # Never feed a model's words back into the command parser.
                self._mute_until = float("inf")
                try:
                    win_say.speak(result[:240], cancel)
                finally:
                    self._mute_until = time.monotonic() + 1.4
        except win_workflow.Stopped as exc:
            stopped = redact(str(exc))[:600]
        except Exception as exc:
            if not cancel.is_set():
                self.notify_ui("error", redact(str(exc))[:240] or "任务失败，请重试。")
        finally:
            with self._lock:
                if cancel.is_set():
                    self.notify_ui("stopped", stopped)
                self._job = None
                self.notify_ui("idle")
