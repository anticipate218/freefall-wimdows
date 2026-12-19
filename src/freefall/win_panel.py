"""Windows assistant panel. Only the Tk thread may touch widgets or dialogs."""

from __future__ import annotations

import queue
import threading
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any
from urllib.parse import urlsplit

from PIL import Image
from .win_profiles import Profile, Settings

_INK = "#182c3a"
_MUTED = "#4a6470"
_TEAL = "#006858"
_BG = "#eff4f5"
_PAPER = "#ffffff"
_FONT = "Microsoft YaHei UI"


def _style(root, compact: bool) -> None:
    from tkinter import ttk

    style = ttk.Style(root)
    style.theme_use("clam")
    style.configure(".", font=(_FONT, 10), foreground=_INK, background=_PAPER)
    style.configure("Page.TFrame", background=_BG)
    style.configure("Title.TLabel", background=_BG, font=(_FONT, 17, "bold"))
    style.configure("Note.TLabel", background=_BG, foreground=_MUTED)
    style.configure("Section.TLabel", font=(_FONT, 10, "bold"))
    style.configure("Hint.TLabel", foreground=_MUTED, font=(_FONT, 9))
    style.configure("TCombobox", padding=3 if compact else 6, arrowsize=14)
    style.map("TCombobox", fieldbackground=[("readonly", _PAPER)])
    style.configure("TEntry", padding=3 if compact else 6)
    style.configure("TButton", padding=(8, 3 if compact else 6), borderwidth=1, background=_BG)
    style.configure("Start.TButton", foreground=_PAPER, background=_TEAL, font=(_FONT, 10, "bold"))
    style.map(
        "Start.TButton",
        background=[("disabled", "#dce6e8"), ("pressed", "#004537"), ("active", "#005447")],
        foreground=[("disabled", _MUTED), ("active", _PAPER)],
    )
    style.configure("Horizontal.TProgressbar", background=_TEAL, troughcolor=_BG, borderwidth=0)


def _text_box(parent, *, rows: int, editable: bool):
    import tkinter as tk
    from tkinter import ttk

    box = ttk.Frame(parent)
    view = tk.Text(
        box,
        width=1,
        height=rows,
        wrap="char",
        font=(_FONT, 11),
        spacing2=3,
        spacing3=4,
        padx=9,
        pady=8,
        background=_PAPER,
        foreground=_INK,
        insertbackground=_INK,
        relief="flat",
        highlightthickness=1,
        highlightcolor=_TEAL,
        highlightbackground="#c9d7dc",
        undo=editable,
        state="normal" if editable else "disabled",
        takefocus=True,
    )
    scroll = ttk.Scrollbar(box, command=view.yview)
    view.configure(yscrollcommand=scroll.set)
    scroll.pack(side="right", fill="y")
    view.pack(fill="both", expand=True)
    view.bind("<Tab>", lambda event: _traverse(view.tk_focusNext()))
    view.bind("<Shift-Tab>", lambda event: _traverse(view.tk_focusPrev()))
    return box, view


def _traverse(widget) -> str:
    widget.focus_set()
    return "break"


@dataclass(frozen=True)
class _Preview:
    """The actual rounded image rectangle, shared by the bitmap and all markers."""

    source: tuple[int, int]
    size: tuple[int, int]
    offset: tuple[int, int]

    @classmethod
    def fit(cls, source: tuple[int, int], canvas: tuple[int, int]) -> _Preview:
        width, height = source
        cw, ch = canvas
        scale = min(max(1, cw - 24) / width, max(1, ch - 24) / height, 1.0)
        w, h = max(1, round(width * scale)), max(1, round(height * scale))
        return cls(source, (w, h), ((cw - w) // 2, (ch - h) // 2))

    def point(self, x: int, y: int) -> tuple[int, int] | None:
        width, height = self.source
        if not (0 <= x < width and 0 <= y < height):
            return None
        # Map pixel centres, with the same scale as the resized image on each axis.
        return (
            self.offset[0] + int((x + 0.5) * self.size[0] / width),
            self.offset[1] + int((y + 0.5) * self.size[1] / height),
        )


class _Job:
    """An isolated mailbox for one operation. No UI references cross the thread boundary."""

    def __init__(self, work: Callable[[threading.Event, Callable[[str], None]], Any]):
        self.cancel = threading.Event()
        self.events: queue.SimpleQueue[tuple[str, Any]] = queue.SimpleQueue()
        self.thread = threading.Thread(target=self._run, args=(work,), daemon=True)
        self.thread.start()

    def _run(self, work):
        try:
            result = work(self.cancel, lambda text: self.events.put(("progress", text)))
        except Exception as exc:
            from .redact import redact

            self.events.put(("error", redact(str(exc)) or "运行失败，请检查服务配置。"))
        else:
            self.events.put(("result", result))


class _Viewer:
    """Keep the source image. Debounce resize events and anchor markers to image pixels."""

    def __init__(self, parent):
        import tkinter as tk

        self.canvas = tk.Canvas(parent, width=1, height=1, background="#e6edef", highlightthickness=0)
        self.canvas.bind("<Configure>", self._schedule)
        self.image: Image.Image | None = None
        self.points: list[tuple[int, int, str]] = []
        self.pending: str | None = None
        self.photo = None
        self._last_fit: _Preview | None = None

    def show(self, image: Image.Image | None, points=()) -> None:
        if image is not self.image:
            self._last_fit = None
            self.photo = None
        self.image = image
        self.points = list(points)
        self.draw()

    def _schedule(self, event):
        if self.pending is not None:
            self.canvas.after_cancel(self.pending)
        self.pending = self.canvas.after(55, self.draw)

    def draw(self):
        from PIL import ImageTk

        canvas = self.canvas
        if self.pending is not None:
            canvas.after_cancel(self.pending)
            self.pending = None
        canvas.delete("all")
        size = canvas.winfo_width(), canvas.winfo_height()
        if self.image is None:
            canvas.create_text(
                size[0] // 2,
                size[1] // 2,
                text="选择画面来源后，在这里预览",
                font=(_FONT, 11),
                fill=_MUTED,
            )
            return
        view = _Preview.fit(self.image.size, size)
        if self._last_fit is None or self._last_fit.size != view.size:
            bitmap = self.image.resize(view.size, Image.Resampling.LANCZOS, reducing_gap=2.0)
            self.photo = ImageTk.PhotoImage(bitmap, master=canvas)
            self._last_fit = view
        canvas.create_image(*view.offset, image=self.photo, anchor="nw")
        for index, (x, y, _) in enumerate(self.points, 1):
            if (point := view.point(x, y)) is None:
                continue
            cx, cy = point
            canvas.create_oval(cx - 10, cy - 10, cx + 10, cy + 10, fill="#aa3021", outline=_PAPER, width=2)
            canvas.create_text(cx, cy, text=str(index), fill=_PAPER, font=(_FONT, -12, "bold"))


_SOURCES = {"示例图片": "sample", "本地图片": "image", "指定应用": "app"}
_SAMPLE_TASK = "请读出任务编号和文件格式，只标出确认导出按钮的位置。"


@dataclass(frozen=True)
class _Request:
    source: str
    target: str
    provider: str | Profile
    prompt: str
    destination: str
    endpoint: str = ""


class Panel:
    """Local preview first. Analysis and confirmed actions are separate operations."""

    def __init__(self, root, backend, profile: Profile | None = None):
        import tkinter as tk
        from tkinter import ttk

        self.root = root
        self.backend = backend
        self.profile = profile
        self.job: _Job | None = None
        self.reviewed: _Request | None = None
        self.closing = False
        self.path = tk.StringVar(root)
        self.application = tk.StringVar(root)
        self.status = tk.StringVar(root, "准备就绪")
        width, height = root.winfo_screenwidth(), root.winfo_screenheight()
        compact = height <= 800 * root.winfo_fpixels("1i") / 96
        _style(root, compact)
        root.title("Freefall  ·  Windows 视觉助手")
        root.configure(background=_BG)
        root.protocol("WM_DELETE_WINDOW", self.close)
        page = ttk.Frame(root, style="Page.TFrame", padding=8 if compact else (20, 12, 20, 14))
        page.pack(fill="both", expand=True)
        page.columnconfigure(1, weight=1)
        page.rowconfigure(1, weight=1)
        ttk.Label(page, text="Freefall", style="Title.TLabel").grid(row=0, column=0, sticky="w", pady=(0, 10))
        ttk.Label(page, text="Windows 视觉助手   /   默认只读", style="Note.TLabel").grid(
            row=0, column=1, sticky="e", pady=(0, 10)
        )
        controls = ttk.Frame(page, padding=10 if compact else 16)
        controls.grid(row=1, column=0, sticky="nsew", padx=(0, 12))
        controls.columnconfigure(0, weight=1)
        controls.rowconfigure(7, weight=1)
        ttk.Label(controls, text="画面来源", style="Section.TLabel").grid(row=0, column=0, sticky="w")
        self.source = ttk.Combobox(controls, values=tuple(_SOURCES), state="readonly", width=32)
        self.source.grid(row=1, column=0, sticky="ew", pady=(5, 7))
        self.source.current(0)
        self.source.bind("<<ComboboxSelected>>", self._source_changed)
        self.pick = ttk.Frame(controls)
        self.pick.grid(row=2, column=0, sticky="ew", pady=(0, 9))
        self.pick.columnconfigure(0, weight=1)
        self.target = ttk.Entry(self.pick, width=1)
        self.capture = ttk.Button(self.pick, text="预览", command=self.preview, width=6)
        self.capture.grid(row=0, column=1, sticky="e")
        self.hint = ttk.Label(self.pick, style="Hint.TLabel")
        self.hint.grid(row=1, column=0, columnspan=2, sticky="w", pady=(5, 0))
        ttk.Label(controls, text="视觉模型", style="Section.TLabel").grid(row=3, column=0, sticky="w")
        choices = list(backend.PROVIDERS.values())
        if profile:
            choices.append("已选 · " + profile.description)
        self.provider = ttk.Combobox(controls, values=choices, state="readonly")
        self.provider.grid(row=4, column=0, sticky="ew", pady=(5, 5))
        self.provider.current(len(choices) - 1 if profile else tuple(backend.PROVIDERS).index("local"))
        self.provider.bind("<<ComboboxSelected>>", self._provider_changed)
        self.privacy = ttk.Label(controls, style="Hint.TLabel")
        self.privacy.grid(row=5, column=0, sticky="w", pady=(0, 10))
        ttk.Label(controls, text="你想做什么？", style="Section.TLabel").grid(row=6, column=0, sticky="w")
        box, self.prompt = _text_box(controls, rows=2 if compact else 4, editable=True)
        box.grid(row=7, column=0, sticky="nsew", pady=(6, 8))
        self.prompt.insert("1.0", _SAMPLE_TASK)
        self.prompt.edit_modified(False)
        self.prompt.bind("<<Modified>>", self._edited)
        self.prompt.bind("<Control-Return>", self._shortcut)
        self.mic = ttk.Button(controls, text="本机录音 5 秒", command=self.dictate)
        self.mic.grid(row=8, column=0, sticky="w")
        ttk.Label(controls, text="Ctrl + Enter 分析", style="Hint.TLabel").grid(row=8, column=0, sticky="e")
        actions = ttk.Frame(controls)
        actions.grid(row=9, column=0, sticky="ew", pady=(14, 0))
        actions.columnconfigure(0, weight=1)
        self.analyze = ttk.Button(actions, text="分析画面", command=self.start, style="Start.TButton")
        self.analyze.grid(row=0, column=0, sticky="ew")
        self.stop = ttk.Button(actions, text="取消", width=6, command=self.cancel)
        self.stop.grid(row=0, column=1, padx=(8, 0))
        self.act = ttk.Button(controls, text="确认并在指定应用中执行…", command=self.execute)
        self.act.grid(row=10, column=0, sticky="ew", pady=(9, 0))
        output = ttk.Frame(page, padding=16)
        output.grid(row=1, column=1, sticky="nsew")
        output.columnconfigure(0, weight=1)
        output.rowconfigure(1, weight=3)
        output.rowconfigure(3, weight=1)
        ttk.Label(output, text="画面预览", style="Section.TLabel").grid(row=0, column=0, sticky="w")
        self.resolution = ttk.Label(output, style="Hint.TLabel")
        self.resolution.grid(row=0, column=0, sticky="e")
        self.viewer = _Viewer(output)
        self.viewer.canvas.grid(row=1, column=0, sticky="nsew", pady=(8, 12))
        ttk.Label(output, text="助手回复", style="Section.TLabel").grid(row=2, column=0, sticky="w")
        box, self.reply = _text_box(output, rows=4, editable=False)
        box.grid(row=3, column=0, sticky="nsew", pady=(8, 0))
        self.bar = ttk.Progressbar(page, mode="indeterminate")
        self.bar.grid(row=2, column=0, columnspan=2, sticky="ew", pady=(10, 5))
        ttk.Label(page, textvariable=self.status, style="Note.TLabel", width=1, anchor="w").grid(
            row=3, column=0, columnspan=2, sticky="ew"
        )
        self.application.trace_add("write", self._clear_preview)
        self.path.trace_add("write", self._clear_preview)
        self.preview_source: tuple[str, str] | None = None
        self._provider_changed()
        self._source_changed()
        root.update_idletasks()
        root.minsize(min(width, controls.winfo_reqwidth() + 385), min(height - 90, root.winfo_reqheight()))
        root.geometry(
            f"{min(width - 28, max(1010, 3 * controls.winfo_reqwidth()))}x{min(height - 90, max(690, root.winfo_reqheight()))}"
        )
        self.preview()

    def _request(self) -> _Request:
        source = _SOURCES[self.source.get()]
        target = {"sample": "", "app": self.application.get(), "image": self.path.get()}[source]
        index = self.provider.current()
        provider = (
            self.profile
            if self.profile and index == len(self.backend.PROVIDERS)
            else tuple(self.backend.PROVIDERS)[index]
        )
        destination = self.provider.get()
        endpoint = ""
        if isinstance(provider, Profile):
            endpoint = provider.url
            destination = f"{provider.model}  ·  {urlsplit(endpoint).netloc}"
        elif provider == "responses":
            try:
                endpoint, model = self.backend.responses_destination()
            except ValueError:
                destination = ""
            else:
                destination = f"{model}  ·  {urlsplit(endpoint).netloc}"
        return _Request(
            source, target.strip(), provider, self.prompt.get("1.0", "end-1c").strip(), destination, endpoint
        )

    def _source_changed(self, event=None):
        source = self._request().source
        self.target.grid(row=0, column=0, sticky="ew", padx=(0, 7))
        self.target.configure(textvariable=self.application if source == "app" else self.path)
        self.capture.configure(text="选图…" if source == "image" else "预览")
        if source == "sample":
            self.target.grid_remove()
        self.hint.configure(
            text={
                "sample": "示例仅使用合成图片。",
                "image": "从本机选择图片，先预览再分析。",
                "app": "输入进程名，如 notepad。仅预览该应用。",
            }[source]
        )
        self._clear_preview()
        self._controls()

    def _provider_changed(self, event=None):
        self._invalidate()
        local = self._request().provider == "local"
        self.privacy.configure(text="图片和问题交给本机模型。" if local else "分析时将发送图片和问题给云端模型。")

    def _clear_preview(self, *_):
        self._invalidate()
        self.preview_source = None
        self.viewer.show(None)
        self.resolution.configure(text="")
        self._answer("")
        self.analyze.state(["disabled"])
        self.status.set("请选择画面并预览")

    def _invalidate(self):
        self.reviewed = None
        self.act.state(["disabled"])

    def _edited(self, event):
        if self.prompt.edit_modified():
            self.prompt.edit_modified(False)
            self._invalidate()

    def _shortcut(self, event):
        self.start()
        return "break"

    def _answer(self, text):
        self.reply.configure(state="normal")
        self.reply.delete("1.0", "end")
        self.reply.insert("1.0", text)
        self.reply.configure(state="disabled")

    def _controls(self):
        busy = self.job is not None
        for widget in self.source, self.provider:
            widget.configure(state="disabled" if busy else "readonly")
        self.prompt.configure(state="disabled" if busy else "normal")
        self.target.configure(
            state="disabled" if busy else ("normal" if self._request().source == "app" else "readonly")
        )
        for button in self.capture, self.mic:
            button.state(["disabled" if busy else "!disabled"])
        self.stop.state(["!disabled" if busy else "disabled"])
        self.analyze.state(["disabled" if busy or self.viewer.image is None else "!disabled"])
        self.act.state(["disabled" if busy or self.reviewed is None else "!disabled"])

    def _begin(self, message: str, work, complete):
        self._invalidate()
        self.status.set(message)
        self.job = _Job(work)
        self._controls()
        self.bar.start(18)
        self.root.after(35, self._poll, self.job, complete)

    def _poll(self, job: _Job, complete):
        if job is not self.job:
            return
        while True:
            try:
                kind, payload = job.events.get_nowait()
            except queue.Empty:
                self.root.after(45, self._poll, job, complete)
                return
            if kind != "progress":
                break
            if not job.cancel.is_set():
                self.status.set(payload)
        self.job = None
        self.bar.stop()
        if self.closing:
            self.root.destroy()
            return
        self._controls()
        if job.cancel.is_set():
            self.status.set("已取消。已完成的操作不会撤销。")
        elif kind == "error":
            self.status.set("未能完成，请查看助手回复。")
            self._answer(payload)
        else:
            complete(payload)
            self._controls()

    def cancel(self):
        if self.job is not None:
            self.job.cancel.set()
            self.status.set("正在停止…")
            self.stop.state(["disabled"])

    def close(self):
        self.closing = True
        if self.job is None:
            self.root.destroy()
        else:
            self.cancel()

    def preview(self):
        from tkinter import filedialog

        if self.job is not None:
            return
        request = self._request()
        if request.source == "image":
            selected = filedialog.askopenfilename(
                parent=self.root,
                title="选择要分析的图片",
                filetypes=[("图片", "*.png *.jpeg *.jpg *.webp *.bmp"), ("所有文件", "*.*")],
            )
            if not selected:
                return
            self.path.set(selected)
            request = self._request()
        if request.source == "app" and not request.target:
            self.status.set("先输入要预览的应用进程名，例如 notepad。")
            return
        self._clear_preview()
        backend = self.backend

        def complete(image):
            current = self._request()
            if (current.source, current.target) != (request.source, request.target):
                return
            self.preview_source = (request.source, request.target)
            self.viewer.show(image)
            self.resolution.configure(text=f"{image.width} × {image.height}")
            self.status.set("已载入。请核对图片，再开始分析。")

        self._begin(
            "正在准备画面…",
            lambda cancel, progress: backend.preview(request.source, request.target, cancel, progress),
            complete,
        )

    def start(self):
        from tkinter import messagebox

        if self.job is not None or self.viewer.image is None:
            return
        request = self._request()
        image = self.viewer.image
        if self.preview_source != (request.source, request.target):
            self._clear_preview()
            return
        if not request.prompt:
            self.status.set("请先输入问题。")
            return
        if request.provider != "local":
            if not request.destination:
                self.status.set("请先设置 Responses API 的 HTTPS 基础地址和模型名，详见使用说明。")
                return
            if not messagebox.askokcancel(
                "发送到云端？",
                f"将预览图片和问题发送给 {request.destination}。请先检查图片中是否有敏感信息。",
                default="cancel",
                parent=self.root,
            ):
                return
            if self.viewer.image is not image or request != self._request():
                return
        backend = self.backend
        self._answer("")
        self.viewer.show(image)

        def complete(result):
            if request != self._request() or image is not self.viewer.image:
                return
            reply, points = result
            points = [
                (x, y, label)
                for x, y, label in points
                if type(x) is int and type(y) is int and 0 <= x < image.width and 0 <= y < image.height
            ]
            if not reply.strip() and not points:
                self.status.set("没有收到有效回复，请重新分析。")
                return
            self.viewer.show(image, points)
            legend = "\n".join(f"{i}   {label}   ({x}, {y})" for i, (x, y, label) in enumerate(points, 1))
            self._answer(f"{reply}\n\n{legend}".strip())
            self.status.set("分析完成。尚未操作应用。")
            if request.source == "app" and request.target:
                self.reviewed = request

        self._begin(
            "正在分析画面…",
            lambda cancel, progress: backend.analyze(image, request.prompt, request.provider, cancel, progress),
            complete,
        )

    def dictate(self):
        if self.job is not None:
            return

        def complete(text):
            if text.strip():
                if self._request().prompt == _SAMPLE_TASK:
                    self.prompt.delete("1.0", "end")
                self.prompt.insert("insert", text.strip())
                self.prompt.focus_set()
                self.status.set("已转写，请核对后手动开始分析。")
            else:
                self.status.set("未识别到语音。")

        self._begin("正在录音，点取消可停止…", self.backend.transcribe, complete)

    def execute(self):
        from tkinter import messagebox

        request = self.reviewed
        if self.job is not None or request is None or request != self._request():
            return
        if request.source != "app" or not request.target:
            return
        image = self.viewer.image
        instance = image.info.get("freefall_instance") if image is not None else None
        if not instance:
            self._clear_preview()
            self.status.set("无法核实应用实例，请重新预览。")
            return
        transfer = (
            ""
            if request.provider == "local"
            else ("执行期间可能多次将最新应用画面、控件文字、字段值和任务上下文发给所选模型服务。")
        )
        if not messagebox.askokcancel(
            "允许后台操作？",
            f"目标应用  {request.target}\n模型  {request.destination}\n\n"
            "仅操作预览时的应用进程。若进程已更换，将停止执行。"
            "助手会读取最新画面并执行点击或输入。实际步骤可能与建议不同。"
            f"{transfer}取消不会撤销已完成的操作。\n\n"
            f"任务\n{request.prompt}",
            icon="warning",
            default="cancel",
            parent=self.root,
        ):
            return
        if self.reviewed is not request or request != self._request() or self.viewer.image is not image:
            return
        backend = self.backend
        # A cancelled or failed task may also have changed the target.
        self._clear_preview()

        def complete(text):
            self._answer(text)
            self.status.set("后台任务已结束。请重新预览，核对结果。")

        self._begin(
            "正在执行后台任务…",
            lambda cancel, progress: backend.background(
                request.target, request.prompt, request.provider, cancel, progress, instance=instance
            ),
            complete,
        )


def main() -> int:
    import tkinter as tk

    from . import win_assistant

    root = tk.Tk()
    try:
        try:
            profile = Settings.load().current
        except ValueError:
            profile = None
        Panel(root, win_assistant, profile)
        root.mainloop()
    finally:
        win_assistant.close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
