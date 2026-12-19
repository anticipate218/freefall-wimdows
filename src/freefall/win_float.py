"""One floating Windows companion. Only an explicit click starts the microphone."""

from __future__ import annotations

import math
import queue
import sys
import time
import tkinter as tk
from tkinter import ttk
from urllib.parse import urlsplit

from PIL import Image, ImageDraw, ImageTk

from . import win_asr_install, win_assistant, win_avatar, win_targets, win_voice, win_write
from .win_voice import Options, VoiceSession, route
from .win_profiles import Profile, Settings
from .win_setup import Connections

_BG = "#101722"
_PANEL = "#1c2737"
_FG = "#f3f8ff"
_DIM = "#a1b2cc"
_MINT = "#79edcf"
_BLUE = "#9dcbff"
_RED = "#ffa898"
_FOLLOW = "跟随前台应用"
_FONT = "Microsoft YaHei UI"


def _label(parent, text, size=13, color=_DIM, family=_FONT, weight="normal", **kwargs):
    return tk.Label(
        parent,
        text=text,
        bg=_BG,
        fg=color,
        font=(family, -size, weight),
        bd=0,
        highlightthickness=0,
        padx=0,
        pady=0,
        **kwargs,
    )


def _button(parent, text, command, *, color=_DIM):
    return tk.Button(
        parent,
        text=text,
        command=command,
        bd=0,
        relief="flat",
        cursor="hand2",
        bg=_BG,
        fg=color,
        activebackground=_PANEL,
        activeforeground=_MINT,
        disabledforeground="#667890",
        font=(_FONT, -13),
        padx=5,
        pady=3,
        highlightthickness=0,
        takefocus=True,
    )


class Icon(tk.Canvas):
    """Keyboard-operable line icons with a high resolution backing image."""

    def __init__(self, parent, name, command, background=_BG):
        super().__init__(
            parent, width=32, height=32, bg=background, bd=0, highlightthickness=0, takefocus=True, cursor="hand2"
        )
        self.command = command
        self.name = name
        self.hover = self.active = False
        self.bind("<ButtonRelease-1>", self.invoke)
        self.bind("<Return>", self.invoke)
        self.bind("<space>", self.invoke)
        for event in ("<Enter>", "<FocusIn>"):
            self.bind(event, lambda _: self.paint(True))
        for event in ("<Leave>", "<FocusOut>"):
            self.bind(event, lambda _: self.paint(False))
        self.paint(False)

    def invoke(self, event=None):
        self.command()
        return "break"

    def destroy(self):
        self.command = None
        super().destroy()

    def paint(self, hover=None):
        if hover is not None:
            self.hover = hover
        color = _FG if self.hover else (_MINT if self.active else _DIM)
        im = Image.new("RGB", (128, 128), self.cget("bg"))
        pen = ImageDraw.Draw(im)
        if self.hover or self.active:
            pen.rounded_rectangle((2, 2, 125, 125), 36, "#26364b" if self.hover else "#19363a")

        def line(*xy):
            pen.line([i * 4 for i in xy], color, 6, "curve")

        if self.name == "pin":
            line(12, 7, 20, 7, 20, 13, 23, 18, 9, 18, 12, 13, 12, 7)
            line(16, 18, 16, 25)
        elif self.name == "settings":
            for y, x in [(11, 13), (21, 19)]:
                line(7, y, 25, y)
                pen.ellipse((x * 4 - 12, y * 4 - 12, x * 4 + 12, y * 4 + 12), _BG, color, 6)
        elif self.name == "close":
            line(10, 10, 22, 22)
            line(10, 22, 22, 10)
        elif self.name == "collapse":
            line(8, 16, 24, 16)
        elif self.name == "send":
            pen.ellipse((1, 1, 126, 126), "#a1f6df" if self.hover else _MINT)
            color = _BG
            line(9, 16, 16, 9, 23, 16)
            line(16, 9, 16, 24)
        elif self.name == "stop":
            pen.ellipse((1, 1, 126, 126), _RED)
            pen.rounded_rectangle((40, 40, 88, 88), 9, _BG)
        elif self.name == "mic":
            if self.active:
                color = _MINT
            pen.rounded_rectangle((50, 23, 78, 71), 14, outline=color, width=6)
            pen.arc((34, 28, 94, 86), 0, 180, color, 6)
            line(16, 21, 16, 26)
            line(12, 26, 20, 26)
        self._image = ImageTk.PhotoImage(im.resize((32, 32), Image.Resampling.LANCZOS), master=self)
        self.delete("all")
        self.create_image(16, 16, image=self._image)


def _round(root, width, height, mini):
    if sys.platform != "win32" or not root.winfo_ismapped():
        return
    import ctypes
    from ctypes import wintypes

    user, gdi = ctypes.windll.user32, ctypes.windll.gdi32
    user.GetParent.restype = wintypes.HWND
    hwnd = wintypes.HWND(user.GetParent(wintypes.HWND(root.winfo_id())) or root.winfo_id())
    create = gdi.CreateEllipticRgn if mini else gdi.CreateRoundRectRgn
    create.restype = wintypes.HANDLE
    args = (1, 1, width - 1, height - 1) if mini else (0, 0, width + 1, height + 1, 36, 36)
    region = wintypes.HANDLE(create(*args))
    if region and not user.SetWindowRgn(hwnd, region, True):
        gdi.DeleteObject(region)


class Companion:
    def __init__(self, root, provider="local", *, onboarding=False, storage=None):
        self.root = root
        self.setup = None
        self.storage = storage
        self.accounts = Settings()
        self.load_error = ""
        if onboarding:
            try:
                self.accounts = Settings.load(path=storage)
            except ValueError as exc:
                self.load_error = str(exc)
        self.session: VoiceSession | None = None
        self.closing = self.expanded = self.mini = False
        self.ready = self.busy = self._error = self._moved = False
        self.active_error = self.message = ""
        self._typing_job = False
        self._frames = {}
        self._avatar_key = self._tick_id = self._pending = None
        self._pulse = 0
        self._meter = [0] * 5
        self.armed_until = self._started = 0.0
        self.width = 388
        self.pinned = True
        self.focus = win_targets.CompanionFocus()
        if onboarding:
            self.focus.current()
        self.screen = tk.BooleanVar(root, False)
        self.has_asr = win_asr_install.available()
        self.enhanced = tk.BooleanVar(root, self.has_asr)
        self.transcript = ""
        self.target = tk.StringVar(root, value=_FOLLOW)
        self.wake = tk.BooleanVar(root, False)
        self.speak = tk.BooleanVar(root, False)
        self.readonly = tk.BooleanVar(root, False)
        self.model = tk.StringVar(root, win_assistant.PROVIDERS[provider])
        root.title("Freefall  ·  跨应用助手")
        root.overrideredirect(True)
        root.attributes("-topmost", True)
        root.configure(bg=_BG)
        root.protocol("WM_DELETE_WINDOW", self.close)
        root.bind("<Alt-F4>", lambda _: self.close())
        root.bind("<Escape>", lambda _: self.interrupt())
        root.bind("<Control-m>", lambda _: self.toggle())
        root.bind("<Control-period>", lambda _: self.compact())
        root.bind("<<CloseSetup>>", lambda _: self.close())
        root.bind("<Map>", lambda ev: self._mapped() if ev.widget == root else None)
        self.card = tk.Frame(root, bg=_BG, padx=16, pady=15)
        self.card.pack(fill="both", expand=True)
        head = tk.Frame(self.card, bg=_BG)
        head.pack(fill="x")
        self.avatar = tk.Label(head, bg=_BG, bd=0, padx=0, pady=0, cursor="hand2")
        self.avatar.pack(side="left", padx=(0, 12))
        self.orb = tk.Label(root, bg=_BG, bd=0, padx=0, pady=0, cursor="hand2")
        for widget in (self.avatar, self.orb):
            widget.bind("<ButtonRelease-1>", self.avatar_click)
            widget.bind("<Button-3>", lambda _: self.compact())
        brand = tk.Frame(head, bg=_BG)
        brand.pack(side="left")
        title = _label(brand, "Freefall", 21, _FG, "Segoe UI", "bold")
        title.pack(anchor="w")
        self.state = _label(brand, "", 12)
        self.state.pack(anchor="w", pady=(2, 0))
        self.exit = Icon(head, "close", self.close)
        self.collapse = Icon(head, "collapse", self.compact)
        self.pin = Icon(head, "pin", self.toggle_pin)
        self.pin.active = True
        self.pin.paint()
        self.settings = Icon(head, "settings", self.toggle_settings)
        for icon in (self.exit, self.collapse, self.pin, self.settings):
            icon.pack(side="right", padx=(2, 0))
            icon.bind("<Enter>", lambda _, item=icon: self._explain(item), add="+")
            icon.bind("<Leave>", lambda _: self._display(), add="+")
        for item in (head, brand, title, self.state, self.avatar, self.orb):
            item.bind("<ButtonPress-1>", self.grab)
            item.bind("<B1-Motion>", self.drag)
        for item in (head, brand, title, self.state):
            item.configure(cursor="fleur")

        self.body = tk.Frame(self.card, bg=_BG)
        self.body.pack(fill="x", pady=(12, 0))
        self.caption = tk.Text(
            self.body,
            bg=_BG,
            fg=_FG,
            font=(_FONT, -14),
            relief="flat",
            padx=3,
            pady=0,
            spacing3=4,
            wrap="char",
            width=1,
            height=1,
            selectbackground="#39506d",
            inactiveselectbackground="#39506d",
            highlightthickness=0,
            bd=0,
            state="disabled",
            takefocus=False,
        )
        self.caption.pack(side="left", fill="both", expand=True)
        self.scroll = ttk.Scrollbar(self.body, command=self.caption.yview)
        self.caption.configure(yscrollcommand=self.scroll.set)
        self.caption.tag_configure("meta", foreground=_DIM, font=("Segoe UI", -13))
        self.caption.tag_configure("drive", foreground=_MINT, font=(_FONT, -14, "bold"))
        self.heard_line = _button(self.card, "", self.revise, color=_BLUE)
        self.heard_line.configure(anchor="w")
        self.consent = tk.Frame(self.card, bg=_BG)
        self.accept = _button(self.consent, "允许", self.approve, color=_MINT)
        self.accept.pack(side="right")
        _button(self.consent, "取消", self.dismiss).pack(side="right", padx=6)
        self.input = tk.Canvas(self.card, bg=_BG, width=356, height=50, highlightthickness=0, bd=0)
        self.input.pack(fill="x", pady=(9, 0))
        im = Image.new("RGB", (1424, 200), _BG)
        ImageDraw.Draw(im).rounded_rectangle((0, 0, 1423, 199), 64, _PANEL, "#34455e", 4)
        self._field = ImageTk.PhotoImage(im.resize((356, 50), Image.Resampling.LANCZOS), master=root)
        self.input.create_image(0, 0, image=self._field, anchor="nw")
        self.listen = Icon(self.input, "mic", self.toggle, _PANEL)
        self.input.create_window(23, 25, window=self.listen)
        self.request = tk.Entry(
            self.input,
            bg=_PANEL,
            fg=_FG,
            insertbackground=_MINT,
            relief="flat",
            highlightthickness=0,
            bd=0,
            font=(_FONT, -14),
            width=1,
        )
        self.input.create_window(178, 25, window=self.request, width=266)
        self.request.bind("<Return>", lambda _: self.send())
        self.placeholder = _label(self.input, "输入任务，按 Enter 执行", 14)
        self.placeholder.configure(bg=_PANEL, cursor="xterm")
        self.placeholder.bind("<Button-1>", lambda _: self.request.focus_set())
        self.request.bind("<FocusIn>", lambda _: self.placeholder.place_forget())
        self.request.bind("<FocusOut>", lambda _: self._hint())
        self._hint()
        self.send_button = Icon(self.input, "send", self.send, _PANEL)
        self.input.create_window(331, 25, window=self.send_button)
        self.footer = tk.Frame(self.card, bg=_BG)
        self.footer.pack(fill="x", pady=(9, 0))
        self.wave = tk.Canvas(self.footer, bg=_BG, width=29, height=18, bd=0, highlightthickness=0)
        self.wave.pack(side="left", padx=(2, 6))
        self.detail = _label(self.footer, "", 12, anchor="w", width=1)
        self.detail.pack(side="left", fill="x", expand=True)
        self.action = _button(self.footer, "开启语音", self.toggle, color=_MINT)
        self.action.pack(side="right")
        self.controls = []
        self.draw_avatar()
        self._settings()
        self._sync_accounts()
        self.describe()
        self._display()
        if onboarding and not self.accounts.initialized:
            self.connections()
        root.update_idletasks()
        root.geometry(f"{self.width}x{root.winfo_reqheight()}+{max(0, root.winfo_screenwidth() - self.width - 34)}+54")
        self._tick_id = root.after(60, self.tick)

    def _settings(self):
        self.options = tk.Frame(self.card, bg=_BG)
        tk.Frame(self.options, height=1, bg=_PANEL).pack(fill="x", pady=(12, 4))
        style = ttk.Style(self.root)
        style.configure("Freefall.TCombobox", padding=5)
        for label, var, values in [
            ("目标应用", self.target, [_FOLLOW]),
            ("模型服务", self.model, list(win_assistant.PROVIDERS.values())),
        ]:
            row = tk.Frame(self.options, bg=_BG)
            row.pack(fill="x", pady=(9, 0))
            _label(row, label).pack(side="left", padx=(3, 14))
            box = ttk.Combobox(
                row,
                textvariable=var,
                values=values,
                state="readonly",
                width=15,
                style="Freefall.TCombobox",
                font=(_FONT, -13),
            )
            box.pack(side="left", fill="x", expand=True)
            if var is self.target:
                self.scope = box
                box.configure(postcommand=self.refresh)
            else:
                self.model_box = box
            self.controls.append(box)
            box.bind("<<ComboboxSelected>>", self.change_model if var is self.model else self.describe)
        self.connect_button = _button(self.options, "管理 API Key  /  导入 CC Switch", self.connections, color=_MINT)
        self.connect_button.pack(anchor="w", pady=(6, 0))
        self.controls.append(self.connect_button)
        speech = tk.Frame(self.options, bg=_BG)
        speech.pack(fill="x", pady=(6, 0))
        for label, var in [
            ("增强语音 · SenseVoice" if self.has_asr else "系统听写 · SAPI", self.enhanced),
            ("允许读屏", self.screen),
        ]:
            check = tk.Checkbutton(
                speech,
                text=label,
                variable=var,
                bg=_BG,
                fg=_FG,
                selectcolor=_PANEL,
                activebackground=_BG,
                activeforeground=_MINT,
                font=(_FONT, -13),
                cursor="hand2",
                bd=0,
                highlightthickness=0,
                command=self.describe,
            )
            check.pack(side="left", expand=True, anchor="w")
            if var is self.enhanced and not self.has_asr:
                check.configure(state="disabled", disabledforeground=_DIM)
            else:
                self.controls.append(check)
        flags = tk.Frame(self.options, bg=_BG)
        flags.pack(fill="x", pady=(11, 9))
        for label, var in [("需说小助手", self.wake), ("语音播报", self.speak), ("只读模式", self.readonly)]:
            check = tk.Checkbutton(
                flags,
                text=label,
                variable=var,
                bg=_BG,
                fg=_FG,
                selectcolor=_PANEL,
                activebackground=_BG,
                activeforeground=_MINT,
                font=(_FONT, -13),
                cursor="hand2",
                bd=0,
                highlightthickness=0,
                command=self.describe,
            )
            check.pack(side="left", expand=True, anchor="w")
            self.controls.append(check)
        _label(
            self.options,
            "允许读屏后，询问屏幕或没有可读窗口时，视觉问题可能把主屏截图发送给所选模型。开麦后环境语音也可能触发操作。"
            + ("" if self.has_asr else "\n运行 Install.cmd --asr 可安装增强语音。"),
            12,
            wraplength=347,
            justify="left",
        ).pack(anchor="w", padx=3)
        self.panel_button = _button(self.options, "图片与手动操作  ↗", self.open_panel, color=_BLUE)
        self.panel_button.pack(anchor="w", pady=(6, 0))
        self.controls.append(self.panel_button)

    def _hint(self):
        if not self.request.get() and self.request.focus_get() is not self.request:
            self.placeholder.place(x=45, y=25, anchor="w")

    def grab(self, e):
        self._moved = False
        self._origin = (e.x_root, e.y_root)
        self._drag = e.x_root - self.root.winfo_x(), e.y_root - self.root.winfo_y()

    def drag(self, e):
        if not self._moved and abs(e.x_root - self._origin[0]) + abs(e.y_root - self._origin[1]) < 5:
            return
        self._moved = True
        x = max(0, min(self.root.winfo_screenwidth() - self.root.winfo_width(), e.x_root - self._drag[0]))
        y = max(0, min(self.root.winfo_screenheight() - self.root.winfo_height(), e.y_root - self._drag[1]))
        self.root.geometry(f"+{x}+{y}")

    def _mapped(self):
        self._shape()
        self._fit()

    def _shape(self):
        _round(self.root, 80 if self.mini else self.width, self.root.winfo_reqheight(), self.mini)

    def resize(self, *, anchor_right=False):
        self.root.update_idletasks()
        h = self.root.winfo_reqheight()
        width = 80 if self.mini else self.width
        offset = self.root.winfo_width() - width if anchor_right else 0
        x = max(0, min(self.root.winfo_x() + offset, self.root.winfo_screenwidth() - width))
        y = max(0, min(self.root.winfo_y(), self.root.winfo_screenheight() - h - 52))
        self.root.geometry(f"{width}x{h}+{x}+{y}")
        self._shape()

    def draw_avatar(self):
        state = "busy" if self.busy else "listening" if self.ready else "error" if self._error else "standby"
        phase = self._pulse % 12
        key = (80 if self.mini else 62, state, phase)
        if key == self._avatar_key:
            return
        self._avatar_key = key
        if key not in self._frames:
            self._frames[key] = ImageTk.PhotoImage(win_avatar.render(*key), master=self.root)
        (self.orb if self.mini else self.avatar).configure(image=self._frames[key])
        if self.mini:
            return
        self.wave.delete("all")
        if self.ready and self.session:
            self._meter = [*self._meter[1:], self.session.level or 0]
        else:
            self._meter = [0] * 5
        for i in range(5):
            span = (
                (2, 4, 6, 4, 2)[i]
                if not self.ready and not self.busy
                else 2 + abs(round(5 * math.sin(i + phase * math.pi / 6)))
            )
            if self.ready and self.session and self.session.level is not None:
                span = 1 + round(6 * math.sqrt(self._meter[i] / 100))
            self.wave.create_line(
                3 + 5 * i, 9 - span, 3 + 5 * i, 9 + span, fill=_MINT if self.ready else _BLUE, capstyle="round", width=2
            )

    def avatar_click(self, event):
        if not self._moved:
            self.interrupt() if self.busy else self.toggle()

    def toggle_pin(self):
        self.pinned = not self.pinned
        self.root.attributes("-topmost", self.pinned)
        self.pin.active = self.pinned
        self.pin.paint()
        self._display()

    def compact(self):
        if self.setup:
            return
        if self.expanded:
            self.toggle_settings()
        self.mini = not self.mini
        if self.mini:
            self.card.pack_forget()
            self.orb.pack()
        else:
            self.orb.pack_forget()
            self.card.pack(fill="both", expand=True)
        self.draw_avatar()
        self.resize(anchor_right=True)
        if not self.mini:
            self._fit()

    def toggle_settings(self):
        if self.setup:
            return
        if self.mini:
            self.compact()
        self.expanded = not self.expanded
        if self.expanded:
            self.options.pack(fill="x")
        else:
            self.options.pack_forget()
        self.settings.active = self.expanded
        self.settings.paint()
        self.resize()

    def refresh(self):
        if self.session is None:
            self.scope.configure(values=[_FOLLOW, *win_targets.apps()])

    def _sync_accounts(self):
        self.custom = {f"{i + 1} · {p.description}": p for i, p in enumerate(self.accounts.profiles)}
        self.model_box.configure(values=[*self.custom, *win_assistant.PROVIDERS.values()])
        if self.accounts.current:
            self.model.set(list(self.custom)[self.accounts.active])
        elif self.accounts.initialized:
            self.model.set(win_assistant.PROVIDERS["local"])

    def change_model(self, event=None):
        if self.session or self.setup:
            return
        choice = self.choice()
        if self.accounts.initialized and (isinstance(choice, Profile) or choice == "local"):
            selected = self.accounts.select(-1 if choice == "local" else self.accounts.profiles.index(choice))
            try:
                selected.save(path=self.storage)
            except ValueError as exc:
                self._sync_accounts()
                self.show(str(exc), error=True)
                return
            self.accounts = selected
        self.describe()

    def connections(self):
        if self.session or self.closing or self.setup:
            return
        if self.mini:
            self.compact()
        if self.expanded:
            self.toggle_settings()
        self._pending = None
        self.consent.pack_forget()
        self.card.pack_forget()
        self.setup = Connections(
            self.root, self.accounts, self._connected, self.resize, error=self.load_error, storage=self.storage
        )
        self.setup.pack(fill="both", expand=True)
        for item in (self.setup.title, self.setup.top):
            item.bind("<ButtonPress-1>", self.grab)
            item.bind("<B1-Motion>", self.drag)
        self.resize()

    def _connected(self, settings):
        self.setup.dispose()
        self.setup = None
        self.accounts = settings
        if settings.initialized:
            self.load_error = ""
        self._sync_accounts()
        self.card.pack(fill="both", expand=True)
        self.describe()
        self.resize()
        self._fit()
        self.root.focus_set()

    def choice(self):
        if self.model.get() in self.custom:
            return self.custom[self.model.get()]
        return next(k for k, v in win_assistant.PROVIDERS.items() if v == self.model.get())

    def describe(self, event=None):
        self._pending = None
        self.consent.pack_forget()
        scope = (
            ("窗口和主屏" if self.screen.get() else "自动识别")
            if self.target.get() == _FOLLOW
            else self.target.get()[:14]
        )
        mode = "只读" if self.readonly.get() else "控制"
        model = "本机" if self.choice() == "local" else self.choice()
        if isinstance(model, Profile):
            model = model.name[:14]
        self.summary = f"{model}  ·  {scope}  ·  {mode}"
        self.detail.configure(text=self.summary)
        self.show(
            "点机器人说话。可以直接提问、翻译、写文档，或说「帮我看看当前窗口」。"
            if self.target.get() == _FOLLOW
            else "已选定目标应用，请在输入框或通过语音下达指令。"
        )

    def _fit(self):
        if self.setup or self.mini or not self.root.winfo_ismapped():
            return
        self.root.update_idletasks()
        count = self.caption.count("1.0", "end-1c", "displaylines")
        lines = 1 + (count[0] if count else self.message.count("\n"))
        if lines > 8:
            self.scroll.pack(side="right", fill="y")
        else:
            self.scroll.pack_forget()
        if int(self.caption.cget("height")) != min(8, lines):
            self.caption.configure(height=min(8, lines))
            self.resize()

    def show(self, text, *, error=False):
        self._error = error
        self.message = text
        self.caption.configure(state="normal", fg=_RED if error else _FG)
        self.caption.delete("1.0", "end")
        self.caption.insert("1.0", text)
        for index, line in enumerate(text.splitlines(), 1):
            if line.startswith("PowerShell ·"):
                self.caption.tag_add("meta", f"{index}.0", f"{index}.end")
            elif line[1:6] == " 盘可用 ":
                self.caption.tag_add("drive", f"{index}.0", f"{index}.3")
        self.caption.configure(state="disabled")
        self.caption.yview_moveto(0)
        self._fit()

    def _explain(self, icon):
        if not self.busy and not self.session:
            self.state.configure(
                text={
                    self.pin: "取消置顶" if self.pinned else "置顶显示",
                    self.settings: "收起设置" if self.expanded else "设置",
                    self.collapse: "收起为机器人",
                    self.exit: "退出助手",
                }[icon]
            )

    def _display(self):
        opened = self.session is not None and not self._typing_job
        if self.busy:
            status = "执行中 · " + ("可说停止" if self.ready else "可中断")
        elif self.ready:
            status = "正在聆听" if not self.wake.get() else "等待小助手"
        else:
            status = "连接麦克风" if opened else "麦克风已关"
        self.state.config(text=status, fg=_MINT if self.ready else _BLUE if self.busy else _DIM)
        self.action.configure(
            text="停止任务" if self.busy else "关闭语音" if opened else "开启语音",
            fg=_RED if self.busy else _MINT,
            command=self.interrupt if self.busy else self.toggle,
        )
        self.listen.active = opened
        self.listen.paint()
        self.send_button.name = "stop" if self.busy else "send"
        self.send_button.paint()
        self.send_button.command = self.interrupt if self.busy else self.send
        for item in self.controls:
            item.configure(
                state="disabled" if self.session else "readonly" if isinstance(item, ttk.Combobox) else "normal"
            )

    def _options(self, text):
        name = self.target.get()
        pinned = None if name == _FOLLOW else win_targets.single_target(name)
        if name != _FOLLOW and not pinned:
            raise ValueError("目标已关闭或有多个同名进程。请重新选择，或改用跟随前台。")
        readonly = self.readonly.get()
        local = text and win_voice.local_command(text, readonly)
        provider = "local" if local else self.choice()
        if text and win_write.requested(text) and not local and not win_voice.win_flow.plan(text):
            win_write.destination(text)
        return Options(
            provider,
            pinned,
            self.wake.get(),
            self.speak.get(),
            readonly,
            None if provider == "local" else route(provider),
            focus=self.focus,
            screen=self.screen.get() and not pinned,
            enhanced=self.has_asr and self.enhanced.get(),
        )

    def dismiss(self):
        self._pending = None
        self.consent.pack_forget()
        self.describe()
        self.resize()

    def approve(self):
        if self._pending:
            opts, text = self._pending
            self._begin(text, opts)

    def _begin(self, text=None, approval=None):
        if self.closing or self.session or self.setup:
            return
        self._pending = None
        self.consent.pack_forget()
        try:
            opts = self._options(text)
            if approval and (approval != opts or (text and text != self.request.get().strip())):
                raise ValueError("指令、目标或模型已变化，请重新提交。")
            if opts.route and not approval:
                if self.mini:
                    self.compact()
                self._pending = opts, text
                url, model = opts.route
                data = "可能发送指令、步骤结果、应用画面、控件文字及字段值"
                if opts.screen:
                    data += "。已允许视觉问题发送主屏截图，可能含其他应用的隐私信息"
                if text and not win_voice.win_flow.plan(text):
                    if win_write.requested(text):
                        data = "仅发送写作要求"
                    elif win_voice.win_dialog.requested(text):
                        data = "仅发送本次问题的文字"
                self.accept.configure(text="仅允许本次" if text else "允许至关麦")
                self.consent.pack(fill="x", before=self.input)
                self.show(f"{model} · {urlsplit(url).netloc}\n{data}，服务可能计费。语音识别留在本机。")
                self.resize()
                return
            if self.expanded:
                self.toggle_settings()
            self.active_error = ""
            self.session = VoiceSession(opts)
            if self._tick_id:
                self.root.after_cancel(self._tick_id)
            self._tick_id = self.root.after(15, self.tick)
            self._typing_job = bool(text)
            if text:
                self._submit(text)
            else:
                self.show("正在加载本机 SenseVoice 语音模型…" if opts.enhanced else "正在连接本机麦克风…")
                self.session.start()
            self._display()
            self.resize()
        except (ValueError, RuntimeError, OSError) as exc:
            if self.session:
                self.session.stop(close=True)
                self.session = None
            self._typing_job = False
            self.show(str(exc), error=True)
            self._display()
            self.resize()

    def _submit(self, text):
        self.clear_transcript()
        self.session.submit(text)
        self.last_submission = text
        self.busy = True
        self._started = time.monotonic()
        self.request.delete(0, "end")
        self._hint()
        self._display()

    def clear_transcript(self):
        self.transcript = ""
        self.heard_line.pack_forget()
        self.heard_line.configure(text="")

    def revise(self):
        if not self.transcript or self.request.get() or self.busy or self._pending:
            return
        self.placeholder.place_forget()
        self.request.insert(0, self.transcript)
        self.request.focus_set()
        self.request.icursor("end")
        self.request.xview_moveto(1)

    def send(self):
        if self.setup:
            return
        text = self.request.get().strip()
        if self.closing:
            return
        if not text or len(text) > 500 or not text.isprintable():
            self.show("请用 1 至 500 个字符描述一项任务。", error=True)
            return
        if win_voice.words(text) in win_voice._STOP | win_voice._OFF:
            if self.session:
                self.session.submit(text)
            else:
                self.show("当前没有正在执行的任务。")
            self.request.delete(0, "end")
            self._hint()
            return
        if self.busy:
            return
        if not self.session:
            self._begin(text)
        elif self.ready and not self.session.closed.is_set():
            try:
                self._submit(text)
            except (RuntimeError, ValueError) as exc:
                self.show(str(exc), error=True)

    def toggle(self):
        if self.setup:
            return
        if self.session:
            self.session.stop(close=True)
            self.state.config(text="正在关闭")
        else:
            self._begin()

    def interrupt(self):
        if self.setup:
            if self.setup.mode != "home" or self.accounts.initialized:
                self.setup.go_back()
        elif self._pending:
            self.dismiss()
        elif self.session:
            self.session.stop()

    def open_panel(self):
        if self.session or self.setup:
            return
        from .win_panel import Panel

        panel_root = tk.Toplevel(self.root)
        selected = self.choice()
        panel = Panel(panel_root, win_assistant, selected if isinstance(selected, Profile) else None)
        if not isinstance(selected, Profile):
            panel.provider.current(tuple(win_assistant.PROVIDERS).index(selected))
        panel._provider_changed()
        self.root.withdraw()

        def restore(event):
            if event.widget is panel_root:
                self.root.deiconify()
                self.root.lift()

        panel_root.bind("<Destroy>", restore, add="+")

    def close(self):
        self.closing = True
        if self.setup:
            self.setup.dispose()
            self.setup = None
        if self.session:
            self.session.stop(close=True)
            self.listen.configure(state="disabled")
            self.state.config(text="关闭中")
        else:
            if self._tick_id:
                self.root.after_cancel(self._tick_id)
            self.root.destroy()

    def event(self, kind, text):
        if kind == "device":
            self.active_error = text
        elif kind == "ready":
            self.ready = True
            self.detail.configure(
                text=("SenseVoice" if self.session.options.enhanced else "系统听写") + "  ·  " + self.summary
            )
            self.show(
                "先说「小助手」，再说指令。" if self.wake.get() else "直接说任务。说「停止」中断，「关闭语音」关麦。"
            )
        elif kind == "transcript":
            self.transcript = text
            excerpt = text[:17] + ("…" if len(text) > 17 else "")
            self.heard_line.configure(text="听到  " + excerpt + "    ·  修改")
            self.heard_line.pack(anchor="w", fill="x", before=self.input, pady=(5, 0))
            self.resize()
        elif kind == "task":
            self.busy = True
            self.armed_until = 0
            self._started = self.session.started
            self.show(text)
            if not self._typing_job and text != getattr(self, "last_submission", None):
                self.last_submission = ""
        elif kind == "progress":
            self.show(text)
        elif kind == "armed":
            self.armed_until = time.monotonic() + 7
            self.show(text)
        elif kind == "idle":
            self.busy = False
            elapsed = self.session.elapsed
            self.detail.configure(text=f"用时 {elapsed:.2f} 秒  ·  {self.summary}")
            if self._typing_job and self.session:
                self.session.stop(close=True)
        elif kind in ("result", "error", "partial", "stopped"):
            self.armed_until = 0
            if kind == "error" and getattr(self, "last_submission", None) and not self.request.get():
                self.placeholder.place_forget()
                self.request.insert(0, self.last_submission)
            if kind in ("error", "result", "stopped"):
                self.last_submission = ""
            self.show(text, error=kind == "error")
        if kind in ("ready", "task", "idle"):
            self._display()

    def tick(self):
        current = self.session
        if not self.setup and self.root.winfo_ismapped() and self.target.get() == _FOLLOW:
            self.focus.current()
        if current:
            while True:
                try:
                    self.event(*current.events.get_nowait())
                except queue.Empty:
                    break
            if current.closed.is_set() and not current.alive():
                if self.transcript:
                    self.clear_transcript()
                    self.resize()
                self.session = None
                self.ready = self.busy = self._typing_job = False
                self.armed_until = 0
                if self.closing:
                    self.root.destroy()
                    return
                if self.active_error:
                    self.show(self.active_error, error=True)
                self._display()
            elif self.ready and self.armed_until and time.monotonic() >= self.armed_until:
                self.armed_until = 0
                self.show("等待唤醒。请说「小助手」和指令。")
            if self.busy:
                self.detail.config(text=f"执行中  {time.monotonic() - self._started:.1f} 秒")
        self._pulse += 1
        if not self.setup:
            self.draw_avatar()
        self._tick_id = self.root.after(70 if current else 230, self.tick)


def main(provider="local"):
    root = tk.Tk()
    root.withdraw()
    companion = Companion(root, provider, onboarding=True)
    root.deiconify()
    try:
        root.mainloop()
    finally:
        if companion.session:
            companion.session.stop(close=True)
        win_assistant.close()


if __name__ == "__main__":
    main()
