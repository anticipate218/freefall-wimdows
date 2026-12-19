"""Inline first-run model connection and profile manager. No dialogs for API errors."""

from __future__ import annotations

import queue
import threading
import tkinter as tk
from pathlib import Path
from tkinter import filedialog, ttk
from urllib.parse import urlsplit
from PIL import ImageTk

from . import win_avatar, win_ccswitch, win_profiles, win_vault
from .win_profiles import OFFICIAL, SERVICES, Profile, Settings

_BG = "#101722"
_TILE = "#1c2737"
_LIGHT = "#f3f8ff"
_MUTED = "#a1b2cc"
_MINT = "#79edcf"
_WARN = "#ffa898"
_FONT = "Microsoft YaHei UI"


def _text(parent, text, size=13, *, color=_MUTED, bold=False):
    return tk.Label(
        parent,
        text=text,
        bg=_BG,
        fg=color,
        font=(_FONT, -size, "bold" if bold else "normal"),
        bd=0,
        padx=0,
        pady=0,
        anchor="w",
        justify="left",
        wraplength=350,
    )


def _action(parent, text, command, *, primary=False, small=False):
    color = _MINT if primary else _BG if small else _TILE
    return tk.Button(
        parent,
        text=text,
        cursor="hand2",
        relief="flat",
        bd=0,
        highlightthickness=0,
        padx=7,
        pady=4 if small else 8,
        font=(_FONT, -13, "bold" if primary else "normal"),
        bg=color,
        fg=_BG if primary else _MUTED if small else _LIGHT,
        activebackground="#a4f4df" if primary else "#304055",
        activeforeground=_BG if primary else _LIGHT,
        disabledforeground="#718296",
        command=command,
    )


class Connections(tk.Frame):
    def __init__(self, parent, settings: Settings, finish, resize, *, error="", storage=None):
        super().__init__(parent, bg=_BG, padx=16, pady=14)
        self.settings = settings
        self.storage = storage
        self.finish = finish
        self.resize = resize
        self.cancel = None
        self.poll_id = None
        self.db_path = None
        self.mode = ""
        self.profile = None
        self.removing = False
        self.rows = []
        self.message = ""
        self.error = error
        self.key = None
        self.top = tk.Frame(self, bg=_BG)
        self.top.pack(fill="x")
        self.icon = ImageTk.PhotoImage(win_avatar.render(46, "standby", 2), master=self)
        tk.Label(self.top, image=self.icon, bg=_BG, bd=0).pack(side="left", padx=(0, 10))
        self.title = _text(self.top, "连接模型服务", 19, color=_LIGHT, bold=True)
        self.title.pack(side="left")
        self.back = _action(self.top, "返回", self.go_back, small=True)
        self.back.pack(side="right")
        self.body = tk.Frame(self, bg=_BG)
        self.body.pack(fill="x", pady=(8, 0))
        self.note = _text(self, "", 12)
        self.note.pack(fill="x", pady=(9, 0))
        self.actions = tk.Frame(self, bg=_BG)
        self.actions.pack(fill="x", pady=(8, 0))
        self.home()

    def _clear(self, mode, title):
        self.abort()
        self._release_address()
        self.mode = mode
        self.removing = False
        self.profile = None
        if self.key is not None:
            self.key.config(state="normal")
            self.key.delete(0, "end")
            self.key = None
        for group in (self.body, self.actions):
            for child in group.winfo_children():
                child.destroy()
        self.title.config(text=title)
        self.back.config(text=("返回" if self.settings.initialized else "退出") if mode == "home" else "返回")
        self.message = ""
        self.note.config(text="")

    def status(self, text, *, error=False, success=False):
        self.message = text
        self.note.config(text=text, fg=_WARN if error else _MINT if success else _MUTED)
        self.resize()

    def abort(self):
        if self.poll_id:
            self.after_cancel(self.poll_id)
            self.poll_id = None
        if self.cancel:
            self.cancel.set()
            self.cancel = None

    def dispose(self):
        self.abort()
        self._release_address()
        if self.key is not None:
            self.key.config(state="normal")
            self.key.delete(0, "end")
        self.finish = self.resize = None
        self.destroy()

    def _release_address(self):
        if getattr(self, "address_trace", None):
            self.address.trace_remove("write", self.address_trace)
            self.address_trace = None

    def go_back(self):
        if self.mode != "home":
            self.home()
        elif self.settings.initialized:
            self.finish(self.settings)
        else:
            self.winfo_toplevel().event_generate("<<CloseSetup>>")

    def home(self):
        self._clear("home", "连接模型服务" if self.settings.initialized else "连接你的 AI")
        _text(self.body, "先选模型，再用语音让助手读图、写作和操作应用。", 13).pack(fill="x", pady=(0, 9))
        if self.error:
            self.reset = _action(self.body, "清除损坏的本地配置", self.clear_broken)
            self.reset.pack(fill="x", pady=4)
        else:
            if self.settings.profiles:
                self.saved = _action(self.body, f"管理已保存的配置   ·   {len(self.settings.profiles)}", self.manage)
                self.saved.pack(fill="x", pady=4)
            self.import_button = _action(self.body, "从 CC Switch 导入  ·  Codex", self.import_page, primary=True)
            self.import_button.pack(fill="x", pady=4)
            self.manual_button = _action(self.body, "手动填写 API Key", self.manual)
            self.manual_button.pack(fill="x", pady=4)
            _text(self.body, "OpenAI  /  OpenRouter  /  自定义兼容接口", 12).pack(fill="x", pady=(8, 3))
        self.offline = _action(self.actions, "仅用本机功能  →", self.use_local, small=True)
        self.offline.pack(side="left")
        self.status(self.error or "默认关麦。仅在你点击测试或授权任务后连接服务。", error=bool(self.error))

    def clear_broken(self):
        if not self.removing:
            self.removing = True
            self.reset.config(text="确认清除 Freefall 本机配置")
            self.status("只清除本机的 Freefall 配置，不修改 CC Switch。", error=True)
            return
        try:
            win_vault.clear(path=self.storage)
        except ValueError as exc:
            self.status(str(exc), error=True)
            return
        self.error = ""
        self.settings = Settings()
        self.home()

    def _store(self, settings, *, finish=True):
        try:
            settings.save(path=self.storage)
        except ValueError as exc:
            self.status(str(exc), error=True)
            return
        self.settings = settings
        if finish:
            self.finish(settings)
        elif settings.profiles:
            self.manage()
        else:
            self.home()

    def use_local(self):
        if self.error:
            self.finish(Settings())
        else:
            self._store(self.settings.select(-1))

    def _box(self, parent, values):
        box = ttk.Combobox(
            parent, state="readonly", values=values, font=(_FONT, -13), width=20, style="Freefall.TCombobox"
        )
        box.pack(fill="x", pady=(3, 8))
        return box

    def manual(self):
        self._clear("manual", "手动连接")
        _text(self.body, "服务 / 接口协议").pack(fill="x")
        self.protocol = self._box(self.body, list(SERVICES.values()))
        self.protocol.current(0)
        self.protocol.bind("<<ComboboxSelected>>", self._change_protocol)
        self.alias = self._entry("配置名称    ·    可选，方便区分同一服务的不同密钥")
        self.url = self._entry("Base URL    ·    例如 https://api.example.org/v1")
        self.model = self._entry("模型 ID    ·    使用服务商提供的名称")
        self.key = self._entry("API Key    ·    Windows 账户加密保存", secret=True)
        self.address = tk.StringVar(self)
        self.url.config(textvariable=self.address)
        self.address_trace = self.address.trace_add("write", self._changed_host)
        self.origin = ""
        self._buttons()
        self.status("测试将发送固定短句或内置示例图，服务可能计费。")

    def _entry(self, label, *, secret=False):
        _text(self.body, label, 12).pack(fill="x")
        entry = tk.Entry(
            self.body,
            show="●" if secret else "",
            bg=_TILE,
            fg=_LIGHT,
            font=("Segoe UI", -14),
            insertbackground=_MINT,
            relief="flat",
            disabledbackground=_TILE,
            disabledforeground=_MUTED,
            bd=0,
            width=1,
            highlightthickness=1,
            highlightcolor=_MINT,
            highlightbackground="#39485d",
            exportselection=False,
        )
        entry.pack(fill="x", pady=(3, 8), ipady=6)
        if secret:
            for event in ("<<Copy>>", "<<Cut>>", "<Control-c>", "<Control-x>"):
                entry.bind(event, lambda _: "break")
        return entry

    def _change_protocol(self, event=None):
        kind = tuple(SERVICES)[self.protocol.current()]
        self.url.config(state="normal")
        self.url.delete(0, "end")
        self.model.delete(0, "end")
        if kind in OFFICIAL:
            self.url.insert(0, OFFICIAL[kind])
            self.url.config(state="disabled")
            if kind == "openrouter":
                self.model.insert(0, "google/gemini-3.1-flash-lite")
        self.key.delete(0, "end")
        self.origin = self.url.get().strip()
        self.status("已切换接口。请为当前服务填写密钥。")

    def _changed_host(self, *args):
        if self.mode != "manual" or self.cancel:
            return
        value = self.address.get().strip()
        if self.origin != value:
            self.origin = value
            if self.key.get():
                self.key.delete(0, "end")
                self.status("地址已更改，请重新输入对应密钥。")

    def _details(self):
        self.details = _text(self.body, "", 13, color=_LIGHT)
        self.details.pack(fill="x", pady=(2, 7))

    def _show_profile(self, p):
        self.profile = p
        self.details.config(text=f"{SERVICES[p.provider]}\n{p.url}\n{p.model}")
        self.removing = False
        if self.mode == "saved":
            self.remove_button.config(text="移除")
        self.status(
            ("只保存配置引用。使用时从 CC Switch 读取密钥。" if p.reference else "使用当前 Windows 账户加密的密钥。")
            + "\n测试仅发送固定短句或示例图，服务可能计费。"
        )

    def import_page(self):
        self._clear("import", "导入 CC Switch")
        row = tk.Frame(self.body, bg=_BG)
        row.pack(fill="x")
        _text(row, "Codex · API Key 配置").pack(side="left")
        self.browse = _action(row, "选择数据库", self.pick, small=True)
        self.browse.pack(side="right")
        self.reload = _action(row, "刷新", self.scan, small=True)
        self.reload.pack(side="right")
        self.selector = self._box(self.body, [])
        self.selector.bind("<<ComboboxSelected>>", self._select)
        self._details()
        self._buttons()
        self.scan()

    def pick(self):
        value = filedialog.askopenfilename(
            parent=self.winfo_toplevel(),
            title="选择 CC Switch 数据库",
            filetypes=[("CC Switch", "*.db"), ("SQLite", "*.sqlite")],
        )
        if value:
            self.db_path = Path(value)
            self.scan()

    def scan(self):
        self.profile = None
        self.selector.set("")
        self.selector.config(values=())
        self.details.config(text="")
        source = self.db_path
        self._job(lambda _: win_ccswitch.list_profiles(source), self._scanned, "正在只读检查 CC Switch…")

    def _scanned(self, items):
        self.rows = items
        if not items:
            self.status("没有可导入的 Codex API Key 配置。登录账号、托管代理和不完整记录会跳过。", error=True)
            return
        self.selector.config(values=[f"{i + 1} · {x.name}  /  {urlsplit(x.url).netloc}" for i, x in enumerate(items)])
        self.selector.set("请选择一项配置")
        self.status(f"找到 {len(items)} 项。选择后核对服务地址和模型。不会切换 CC Switch 的当前服务。")

    def _select(self, event=None):
        index = self.selector.current()
        if index < 0:
            return
        self.profile = None
        self.details.config(text="")
        try:
            p = (
                Profile.imported(self.rows[index], self.db_path)
                if self.mode == "import"
                else self.settings.profiles[index]
            )
            self._show_profile(p)
        except ValueError as exc:
            self.status(str(exc), error=True)

    def manage(self):
        self._clear("saved", "已保存的配置")
        _text(self.body, "选择要启用或测试的服务").pack(fill="x")
        self.selector = self._box(
            self.body, [f"{i + 1} · {p.description}" for i, p in enumerate(self.settings.profiles)]
        )
        self.selector.current(max(0, self.settings.active))
        self.selector.bind("<<ComboboxSelected>>", self._select)
        self._details()
        self.remove_button = _action(self.body, "移除", self.remove, small=True)
        self.remove_button.pack(anchor="e")
        self._buttons()
        self._select()

    def remove(self):
        if not self.removing:
            self.removing = True
            self.remove_button.config(text="确认移除此项")
            self.status("仅从 Freefall 移除，不影响上游账户或 CC Switch。", error=True)
            return
        self._store(self.settings.remove(self.selector.current()), finish=False)

    def _buttons(self):
        self.test = _action(self.actions, "测试连接", lambda: self.check(False))
        self.test.pack(side="left", expand=True, fill="x")
        self.vision = _action(self.actions, "测试识图", lambda: self.check(True))
        self.vision.pack(side="left", padx=6, expand=True, fill="x")
        self.apply = _action(self.actions, "启用" if self.mode == "saved" else "保存并启用", self.accept, primary=True)
        self.apply.pack(side="right", fill="x", expand=True)

    def get_profile(self):
        if self.mode == "manual":
            kind = tuple(SERVICES)[self.protocol.current()]
            url = self.url.get().strip().rstrip("/")
            return Profile(
                self.alias.get().strip() or SERVICES[kind], kind, url, self.model.get().strip(), self.key.get().strip()
            ).checked()
        if not self.profile:
            raise ValueError("请先选择要使用的配置。")
        return self.profile

    def accept(self):
        if self.cancel:
            return
        try:
            p = self.get_profile()
            if p.reference:
                p.secret()
            selection = self.settings.select(self.selector.current()) if self.mode == "saved" else self.settings.add(p)
            self._store(selection)
        except ValueError as exc:
            self.status(str(exc), error=True)

    def check(self, vision):
        if self.cancel:
            return
        try:
            p = self.get_profile()
        except ValueError as exc:
            self.status(str(exc), error=True)
            return
        self._job(
            lambda cancel: win_profiles.probe(p, cancel, vision=vision),
            lambda message: self.status(message, success=True),
            "正在测试识图…" if vision else "正在测试文字连接…",
        )

    def _job(self, work, done, message):
        if self.cancel:
            return
        stopped = self.cancel = threading.Event()
        output = queue.SimpleQueue()
        controls = {}
        for group in (self.body, self.actions, *self.body.winfo_children()):
            if not isinstance(group, tk.Frame):
                continue
            for child in group.winfo_children():
                if isinstance(child, (tk.Button, tk.Entry, ttk.Combobox)):
                    controls[child] = child.cget("state")
                    child.config(state="disabled")
        self.back.config(text="取消")
        self.status(message)

        def worker():
            try:
                output.put((True, work(stopped)))
            except InterruptedError:
                output.put((False, "已取消。"))
            except ValueError as exc:
                output.put((False, str(exc)))
            except Exception:
                output.put((False, "连接失败，请检查模型服务。"))

        def poll():
            if stopped.is_set():
                return
            try:
                ok, value = output.get_nowait()
            except queue.Empty:
                self.poll_id = self.after(40, poll)
                return
            self.cancel = self.poll_id = None
            self.back.config(text="返回")
            for child, state in controls.items():
                child.config(state=state)
            if ok:
                done(value)
            else:
                self.status(value, error=True)

        threading.Thread(target=worker, daemon=True).start()
        self.poll_id = self.after(40, poll)
