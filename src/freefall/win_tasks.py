"""Local plans for queries and offline sorting lessons. No user-provided shell arguments."""

from __future__ import annotations

import os
import re
import subprocess
import sys
import time
import unicodedata
from dataclasses import dataclass
from pathlib import Path

from . import win_local, win_sort, win_system


@dataclass(frozen=True)
class Plan:
    query: str | None
    lesson: str = ""
    launch: bool = False

    @property
    def writes(self):
        return bool(self.lesson)


_SORT = re.compile(
    r"(?:请)?(?:帮我|给我)?(?:打开(?:软件|浏览器|edge)[,、]?)?"
    r"(?:做|写|生成|创建|制作|实现|演示|运行|打开)(?:一下|一份|一个|个)?(?:小的?|简单的?)?"
    r"(?:可视化的?)?(?:冒泡|插入|选择)?排序(?:算法)?(?:的)?(?:小?程序|动画|示例|演示)?"
    r"(?:[,、]?(?:并且|并|然后|再|和)?(?:进行|做成|做个)?可视化(?:演示|动画|页面)?)?"
    r"(?:[,、]?(?:并且|并|然后|再)?(?:打开|运行|演示|播放)(?:它|页面|演示)?)?"
)


def plan(text: str) -> Plan | None:
    if kind := win_system.match(text):
        return Plan(kind)
    if not text.isprintable() or len(text) > 500:
        return None
    line = unicodedata.normalize("NFKC", text).lower().replace(" ", "").rstrip("。!.")
    if "排序" not in line or "?" in line:
        return None
    demo, *remaining = re.split(
        r"[,、]?(?:以及|同时|然后|再|并且|并)?(?=(?:操作终端写查看命令|(?:在|用|通过)?(?:powershell|终端)(?:里|中)?(?:查看|查询)|(?:看看|查看|查询)(?:各|磁盘|硬盘|内存|系统|[a-z]盘)))",
        line,
        maxsplit=1,
    )
    if not _SORT.fullmatch(demo):
        return None
    kind = None
    if remaining:
        query = remaining[0].removeprefix("操作终端写查看命令").lstrip(",、")
        kind = win_system.match(query)
        if not kind:
            return None
    return Plan(kind, demo, bool(re.search("打开|演示|播放|运行", demo)))


def _environment():
    return {
        k: v
        for k, v in os.environ.items()
        if k.upper()
        in {
            "SYSTEMROOT",
            "WINDIR",
            "TEMP",
            "TMP",
            "USERPROFILE",
            "LOCALAPPDATA",
            "APPDATA",
            "PROGRAMDATA",
            "PROGRAMFILES",
            "PROGRAMFILES(X86)",
            "COMMONPROGRAMFILES",
            "HOMEDRIVE",
            "HOMEPATH",
        }
    }


def _check(cancel):
    if cancel.is_set():
        raise InterruptedError("已停止")


def _verify(path, lesson, cancel):
    source, page = win_sort._files(win_sort._algorithm(lesson))
    if path.with_suffix(".py").read_bytes() != source or path.read_bytes() != page:
        raise ValueError("演示文件发生变化，已停止运行。")
    python = Path(sys.executable)
    if python.name.lower() == "pythonw.exe":
        python = python.with_name("python.exe")
    _check(cancel)
    with subprocess.Popen(
        [str(python), "-I", "-B", "-X", "utf8", "-"],
        cwd=python.parent,
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL,
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        env=_environment(),
    ) as child:
        try:
            deadline = time.monotonic() + 8
            child.stdin.write(source)
            child.stdin.close()
            while child.poll() is None:
                if cancel.wait(0.025):
                    raise InterruptedError("已停止")
                if time.monotonic() > deadline:
                    raise TimeoutError("验证排序程序超时。")
            if child.returncode or child.stdout.read().strip() != str(sorted(win_sort._SAMPLE)).encode():
                raise ValueError("排序运行结果未通过核对。")
        finally:
            if child.poll() is None:
                child.kill()
    _check(cancel)


def open_demo(path: Path):
    """Use a fixed application, local URL, dedicated profile and no inherited API keys."""
    for base in ("ProgramFiles(x86)", "ProgramFiles"):
        if not os.environ.get(base):
            continue
        edge = Path(os.environ[base]) / "Microsoft/Edge/Application/msedge.exe"
        if edge.is_file():
            profile = Path(os.environ["LOCALAPPDATA"]) / "Freefall" / "Demo"
            subprocess.Popen(
                [
                    str(edge),
                    "--no-first-run",
                    "--no-default-browser-check",
                    "--disable-sync",
                    "--disable-background-networking",
                    f"--user-data-dir={profile}",
                    "--app=" + path.as_uri() + "#play",
                ],
                env=_environment(),
                cwd=edge.parent,
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )
            return
    raise FileNotFoundError("未找到 Microsoft Edge。可双击生成的 HTML 文件。")


def run(plan: Plan, cancel, progress) -> str:
    _check(cancel)
    receipts = []
    try:
        if plan.lesson:
            directory = win_local.ROOT.parent / "Freefall-作品"
            directory.mkdir(exist_ok=True)
            path = win_sort.create(directory, plan.lesson, cancel, progress)
            receipts.append(f"已保存 {path.stem} 的 Python 和 HTML\n{path.parent}")
            progress("正在运行 Python 并核对排序结果…")
            _verify(path, plan.lesson, cancel)
            receipts.append("排序通过 · " + "  ".join(map(str, sorted(win_sort._SAMPLE))))
            if plan.launch:
                progress("正在打开排序演示…")
                _check(cancel)
                open_demo(path)
                receipts.append("已请求 Edge 播放演示")
        if plan.query:
            _check(cancel)
            receipts.append(win_system.query(plan.query, cancel, progress))
    except InterruptedError:
        raise
    except (OSError, ValueError, RuntimeError) as exc:
        if not receipts:
            raise
        raise RuntimeError("\n".join([*receipts, str(exc)])) from exc
    return "\n".join(receipts)
