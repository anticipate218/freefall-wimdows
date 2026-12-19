"""Reproducible Mandarin benchmark. No microphone, application actions or network access."""

from __future__ import annotations

import argparse
import statistics
import threading
import time
from unittest.mock import patch

from freefall import win_asr, win_listen


PHRASES = [
    "你好，你能做些什么",
    "帮我看一下这张图片里有什么",
    "我现在的屏幕上有哪些内容",
    "这个报错是什么意思",
    "把早上好翻译成英文",
    "帮我解释一下什么是机器学习",
    "写一份关于春天的爱情短剧剧本并保存到桌面",
    "帮我查一下电脑还剩多少内存",
    "查看磁盘空间和内存，生成表格和可视化报告，然后打开报告",
    "打开计算器",
    "在记事本里向下滚动",
    "请帮我打开记事本，然后输入文字你好世界",
    "做一个冒泡排序可视化",
    "停止",
    "关闭语音",
    "小助手，请帮我总结一下当前页面",
    "麻烦你帮我看一下这个窗口里面的文字",
    "帮我看看电脑的内存还剩多少",
    "把刚才的结果生成表格",
    "请用简单的语言给我解释一下光合作用的原理",
]


def _audio(line):
    from win32com.client.dynamic import Dispatch

    speaker = Dispatch("SAPI.SpVoice")
    speaker.Voice = speaker.GetVoices("Language=804;Vendor=Microsoft").Item(0)
    memory = Dispatch("SAPI.SpMemoryStream")
    memory.Format.Type = 18
    speaker.AudioOutputStream = memory
    speaker.Speak(line)
    return bytes(16000) + bytes(memory.GetData()) + bytes(56000)


def _baseline(pcm):
    from win32com.client.dynamic import Dispatch

    def bind(engine):
        memory = Dispatch("SAPI.SpMemoryStream")
        memory.Format.Type = 18
        memory.SetData(pcm)
        memory.Seek(0, 0)
        engine.AllowAudioInputFormatChangesOnNextSet = False
        engine.AudioInputStream = memory

    result = []
    with patch.object(win_listen, "_input", bind):
        try:
            win_listen.listen(threading.Event(), result.append, lambda: None, lambda _: None)
        except RuntimeError as exc:
            if str(exc) != win_listen._DISCONNECTED:
                raise
    return result


def _new(decoder, pcm, timings):
    result = []

    def timed(buf):
        start = time.perf_counter()
        text = decoder(buf)
        timings.append(round((time.perf_counter() - start) * 1000))
        return text

    phrases = win_asr._Phrases(timed, result.append, None)
    for i in range(0, len(pcm) - 959, 960):
        phrases.feed(pcm[i : i + 960], lambda: True, False)
    return result


def _norm(line):
    return "".join(x.casefold() for x in line if x.isalnum())


def main():
    import numpy as np

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--baseline", action="store_true", help="also check the local Microsoft zh-CN speech pack")
    args = parser.parse_args()
    decoder = win_asr.Decoder()
    timings = []
    results = {"clean": [], "noise": []}
    if args.baseline:
        results["SAPI"] = []
    for i, line in enumerate(PHRASES):
        pcm = _audio(line)
        noisy = (
            (
                np.frombuffer(pcm, dtype="<i2").astype(float) * 0.55
                + np.random.default_rng(i).normal(0, 120, len(pcm) // 2)
            )
            .clip(-32768, 32767)
            .astype("<i2")
            .tobytes()
        )
        hypotheses = {"clean": _new(decoder, pcm, timings), "noise": _new(decoder, noisy, [])}
        if args.baseline:
            hypotheses["SAPI"] = _baseline(pcm)
        for name, parts in hypotheses.items():
            ok = len(parts) == 1 and _norm(parts[0]) == _norm(line)
            results[name].append(ok)
            if not ok:
                print(name, line, "=>", parts)
    for name, checks in results.items():
        print(f"{name}: {sum(checks)}/{len(checks)} exact utterances")
    if timings:
        print(f"Median final decode only: {statistics.median(timings):.1f} ms")


if __name__ == "__main__":
    main()
