"""Opt-in, offline acceptance test on the Freefall fixture window only.

Run from a built checkout using the portable Python with -I -B -X utf8.
Requires the release freefall-fixture.exe from the Windows Rust crate.
"""

from __future__ import annotations

import os
import queue
import subprocess
import sys
import threading
import time
from pathlib import Path

from freefall import win_assistant as assistant
from freefall import win_bridge

ROOT = Path(__file__).resolve().parents[1]
FIXTURE = ROOT / "clients/target/release/freefall-fixture.exe"
TARGET = FIXTURE.stem


def verify(task: str, expected: str) -> None:
    cancel = threading.Event()
    events: queue.Queue[str] = queue.Queue()
    start = time.monotonic()
    env = {k: os.environ[k] for k in ("SystemRoot", "TEMP", "TMP", "USERPROFILE") if k in os.environ}
    with subprocess.Popen(
        [FIXTURE], env=env, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, text=True, encoding="utf-8"
    ) as app:
        timer = threading.Timer(100, cancel.set)
        timer.start()
        try:

            def read_events():
                for line in app.stdout:
                    events.put(line.strip())

            threading.Thread(target=read_events, daemon=True).start()
            if events.get(timeout=10) != f"ready pid={app.pid}":
                raise RuntimeError("Fixture startup failed")
            image = assistant.preview("app", TARGET, cancel, print)
            instance = image.info["freefall_instance"]
            if int(instance.split(":")[0]) != app.pid:
                raise RuntimeError("The preview is not our fixture")
            advice, points = assistant.analyze(image, task, "local", cancel, print)
            print(f"Preview returned {len(advice)} characters and {len(points)} marker(s)")
            if app.poll() is not None or not events.empty():
                raise RuntimeError("Unexpected fixture state before acting")
            result = assistant.background(TARGET, task, "local", cancel, print, instance=instance)
            print(result)
            receipt = events.get(timeout=5)
            if receipt != f"pressed name={expected}" or "填写控件 → 按下控件" not in result.splitlines()[0]:
                raise AssertionError(f"Unexpected receipt: {receipt!r}")
            time.sleep(0.5)
            if not events.empty():
                raise AssertionError("Duplicate button press")
            print(f"PASS {receipt} ({time.monotonic() - start:.2f}s)")
        finally:
            timer.cancel()
            if app.poll() is None:
                app.terminate()
            app.wait(timeout=8)


def main():
    if sys.platform != "win32" or not FIXTURE.is_file() or not win_bridge._CLIENT.is_file():
        raise RuntimeError("Build the Windows client and fixture first")
    if not sys.flags.isolated or not Path(assistant.__file__).is_relative_to(Path(sys.executable).parents[1]):
        raise RuntimeError("Run with the portable runtime in isolated mode")
    try:
        config = assistant.configuration("local", threading.Event(), print)
        if not config.base_url("openai-compatible").startswith("http://127.0.0.1:"):
            raise RuntimeError("This test requires the offline model")
        verify("Type Jade in the Name field and click the Press me button once.", "Jade")
        verify("在 Name 输入框填写 Maple，然后点击一次 Press me 按钮。", "Maple")
    finally:
        assistant.close()


if __name__ == "__main__":
    main()
