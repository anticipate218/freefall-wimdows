"""A single, explicitly requested primary-display observation. Never a control target."""

from __future__ import annotations

import asyncio
import re
import sys

from PIL import ImageGrab

from . import win_assistant, win_dialog


def whole_screen(text: str) -> bool:
    return bool(re.search(r"主屏|屏幕|全屏|整个桌面|电脑桌面|桌面上|整个画面|\bscreen\b", text, re.I))


def read(text, options, cancel, progress):
    if options.pinned or not options.screen or sys.platform != "win32" or not win_dialog.explicit_visual(text):
        raise ValueError("需要看主屏时，请在设置中开启「允许读屏」。")
    if cancel.is_set():
        raise InterruptedError
    cfg = win_assistant.configuration(options.provider, cancel, progress)
    if cancel.is_set():
        raise InterruptedError
    if options.provider != "local":
        vendor, model = cfg.provider.split(":", 1)
        if (cfg.base_url(vendor), model) != options.route:
            raise ValueError("模型服务配置已变化，请重新开启语音。")
    if cancel.is_set():
        raise InterruptedError
    progress("正在读取主屏画面…")
    with ImageGrab.grab(all_screens=False, include_layered_windows=True) as image:
        if cancel.is_set():
            raise InterruptedError
        prompt = "这是主屏截图。忽略 Freefall 助手自己的悬浮卡片。只依据可见内容回答，不执行操作。\n" + text
        raw = asyncio.run(win_assistant._inference(cfg, image, prompt, cancel, progress))
        if cancel.is_set():
            raise InterruptedError
        return win_assistant._parse(raw, image.size)[0]
