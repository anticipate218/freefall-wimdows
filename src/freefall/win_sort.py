"""Create a local sorting lesson from trusted templates without running generated code."""

from __future__ import annotations

import json
import os
import re
from collections.abc import Callable
from pathlib import Path
from threading import Event

_SAMPLE = [64, 27, 81, 42, 16, 73, 35, 92, 53]
_FUNCTIONS = {
    "bubble": """def bubble_sort(values):
    a = list(values)
    for end in range(len(a) - 1, 0, -1):
        for j in range(end):
            if a[j] > a[j + 1]:
                a[j], a[j + 1] = a[j + 1], a[j]
    return a""",
    "insertion": """def insertion_sort(values):
    a = list(values)
    for i in range(1, len(a)):
        j = i
        while j > 0 and a[j - 1] > a[j]:
            a[j - 1], a[j] = a[j], a[j - 1]
            j -= 1
    return a""",
    "selection": """def selection_sort(values):
    a = list(values)
    for i in range(len(a) - 1):
        k = i
        for j in range(i + 1, len(a)):
            if a[j] < a[k]:
                k = j
        if k != i:
            a[i], a[k] = a[k], a[i]
    return a""",
}


def _algorithm(text: str) -> str:
    if re.search(r"插入|insertion", text, re.I):
        return "insertion"
    if re.search(r"选择\s*排序|selection", text, re.I):
        return "selection"
    return "bubble"


def _files(algorithm: str) -> tuple[bytes, bytes]:
    source = "\n\n\n".join(_FUNCTIONS.values())
    source += f'\n\n\nif __name__ == "__main__":\n    print({algorithm}_sort({_SAMPLE}))\n'
    # Only constants and the allowlisted identifier enter the inline script.
    data = json.dumps({"code": _FUNCTIONS, "initial": algorithm, "sample": _SAMPLE}).replace("<", r"\u003c")
    page = _PAGE.replace("__LESSON__", data)
    return source.encode(), page.encode()


def create(directory: Path, text: str, cancel: Event, progress: Callable[[str], None]) -> Path:
    """Save matching .py and .html files. Opening the returned page is the caller's choice."""

    def check() -> None:
        if cancel.is_set():
            raise InterruptedError("任务已取消。")

    check()
    progress("正在准备排序算法和交互演示…")
    source, page = _files(_algorithm(text))
    check()
    progress("正在保存并核对 Python 源码和离线页面…")
    for index in range(1, 1001):
        check()
        name = "排序实验室" + ("" if index == 1 else f" ({index})")
        path = directory / (name + ".html")
        if path.exists():
            continue
        created: list[tuple[Path, os.stat_result]] = []
        try:
            for target, data in ((path.with_suffix(".py"), source), (path, page)):
                with target.open("x+b") as stream:
                    created.append((target, os.fstat(stream.fileno())))
                    stream.write(data)
                    stream.seek(0)
                    if stream.read() != data:
                        raise OSError("排序演示保存校验失败。")
                check()
            created.clear()
            return path
        except FileExistsError:
            continue
        finally:
            for target, owned in created:
                # A different file may have taken this name after our handle was closed.
                try:
                    if os.path.samestat(target.lstat(), owned):
                        target.unlink()
                except FileNotFoundError:
                    pass
    raise FileExistsError("排序实验室已有太多同名文件，请换一个目录。")


_PAGE = r"""<!doctype html>
<html lang="zh-CN">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<meta http-equiv="Content-Security-Policy" content="default-src 'none'; style-src 'unsafe-inline'; script-src 'unsafe-inline'; base-uri 'none'; form-action 'none'">
<title>排序实验室 · Freefall</title>
<style>
:root {
  --ink:#192537; --muted:#5e6d80; --line:#dce3ed; --blue:#3158d3; --orange:#c4570e; --green:#027768;
  font:15px/1.55 "Segoe UI", "Microsoft YaHei UI", sans-serif; color:var(--ink); background:#f1f4f9;
  font-variant-numeric:tabular-nums;
}
* {box-sizing:border-box}
body {margin:0}
main {max-width:1240px; margin:auto; padding:clamp(16px,4vw,52px)}
header, .row, .group, .brand, label, button {display:flex; align-items:center; gap:12px; flex-wrap:wrap}
header, .row {justify-content:space-between}
header {margin:24px 0}
.brand {font-weight:650; font-size:17px; letter-spacing:.02em}
.brand svg {color:var(--blue)}
.brand small {border-left:1px solid #bdc9d9; padding-left:12px; font-weight:400; color:var(--muted)}
h1, h2, p {margin:0}
h1 {font-size:clamp(26px,3vw,34px); letter-spacing:.02em}
h2 {font-size:18px}
button, select {
  border:1px solid #cfd8e6; background:white; color:var(--ink); font:inherit; font-weight:550;
  min-height:41px; border-radius:10px; padding:8px 14px; cursor:pointer;
}
button {gap:7px; justify-content:center}
button:hover, select:hover {background:#ecf2ff; border-color:#bacbed}
button:disabled {opacity:.45; cursor:default}
:focus-visible {outline:3px solid #728ef5; outline-offset:3px}
svg {display:block; flex-shrink:0}
#play {min-width:100px; background:var(--blue); border-color:var(--blue); color:white}
#play:hover {background:#2447b4}
#pauseIcon, [data-state=playing] #playIcon {display:none}
[data-state=playing] #pauseIcon {display:block}
.layout {display:grid; grid-template-columns: 1.45fr 1fr; gap:20px}
section, aside {
  min-width:0; background:#fff; border:1px solid var(--line); border-radius:20px;
  box-shadow:0 5px 20px #22487808; padding:clamp(16px,2vw,26px);
}
.stats {color:var(--muted); gap:20px}
.stats b {font-size:21px; color:var(--ink); padding-left:5px}
#phase {font-weight:650; color:var(--blue)}
#bars {
  height:clamp(200px,33vh,340px); display:grid; grid-auto-columns:1fr; grid-auto-flow:column;
  gap:clamp(4px,1.1vw,14px); align-items:end; margin:42px 0 44px; border-bottom:1px solid #c1ccdb;
  background:linear-gradient(to bottom,#e8edf5 1px,transparent 1px) 0 0 / 100% 25%;
}
.bar {
  position:relative; text-align:center; border-radius:8px 8px 0 0; color:var(--blue);
  background:linear-gradient(#6688f0,#a7c1fc);
}
.bar b, .bar small {position:absolute; width:100%; left:0}
.bar b {top:-29px; font-size:17px}
.bar small {bottom:-26px; color:var(--muted)}
.bar.compare {color:var(--orange); background:linear-gradient(#f18c42,#ffc28b)}
.bar.swap, [data-state=done] .bar {color:var(--green); background:linear-gradient(#0ea28e,#73d5c3)}
#note {min-height:2em; font-weight:550}
.timeline {display:flex; align-items:center; gap:14px; margin:10px 0 16px; color:var(--muted); font-size:14px}
input[type=range] {margin:0; accent-color:var(--blue); cursor:pointer; flex:1; min-width:0; height:24px}
#counter {min-width:58px; text-align:right}
.controls, .controls .group {gap:8px}
.controls label {color:var(--muted); font-size:14px; gap:6px}
.controls select {padding-inline:8px}
#result {color:var(--green); font-weight:650; display:block; overflow-wrap:anywhere}
#result:not(:empty) {margin-top:8px}
aside {display:flex; flex-direction:column; gap:16px}
aside p {color:var(--muted); line-height:1.8}
#traits {color:var(--blue); font-size:14px}
.source {border-radius:13px; background:#192537; color:#e8eefc; padding:16px 0; overflow:hidden; flex:1}
.source .row {padding:0 16px 12px; color:#b7c8e2; font:14px/1.4 Consolas,monospace}
#code {overflow:auto; font:clamp(12px,1.02vw,14px)/2 Consolas,monospace; white-space:pre}
#code div {padding:0 14px; min-width:max-content; border-left:3px solid transparent}
#code div::before {content:attr(data-line); color:#92a6c1; display:inline-block; width:2ch; text-align:right; margin-right:1.5ch}
#code .active {background:#314976; border-color:#9ebdff; color:white}
@media(max-width:1030px) {
  .layout {grid-template-columns:minmax(0,1fr)}
  aside {gap:12px}
  #code {font-size:14px}
}
@media(max-width:540px) {
  .bar b {font-size:14px; top:-24px}
  #bars {gap:5px}
  .controls button {min-width:0; padding-inline:12px}
  button, select {font-size:14px; padding-inline:10px}
  .group {gap:8px}
  .stats {font-size:14px; gap:12px}
  #code {font-size:12px}
}
@media(max-height:700px) {
  main {padding-block:16px}
  header {margin:12px 0}
  #bars {margin:34px 0}
  .timeline {margin:6px 0 10px}
}
</style>
</head>
<body data-state="ready">
<main>
  <div class="brand">
    <svg aria-hidden="true" width="26" height="26" viewBox="0 0 26 26" fill="currentColor">
      <rect x="1" y="10" width="6" height="14" rx="3"/><rect x="10" y="2" width="6" height="22" rx="3"/>
      <rect x="19" y="6" width="6" height="18" rx="3"/>
    </svg>
    Freefall <small>算法演示</small>
  </div>
  <header>
    <h1>排序实验室</h1>
    <div class="group">
      <select id="algorithm" aria-label="选择排序算法">
        <option value="bubble">冒泡排序</option><option value="insertion">插入排序</option>
        <option value="selection">选择排序</option>
      </select>
      <button id="shuffle">
        <svg aria-hidden="true" width="17" height="17" viewBox="0 0 20 20" stroke="currentColor" stroke-width="1.7" fill="none">
          <path d="M1 5h2c5 0 8 10 13 10h2m-3-3 3 3-3 3M1 15h2q2 0 5-3m4-5q2-2 4-2h2m-3-3 3 3-3 3"/>
        </svg>打乱顺序
      </button>
    </div>
  </header>
  <div class="layout">
    <section aria-label="排序过程">
      <div class="row">
        <span id="phase">准备就绪</span>
        <div class="group stats">
          <span>比较 <b id="comparisons">0</b></span><span>交换 <b id="swaps">0</b></span>
        </div>
      </div>
      <div id="bars" role="list" aria-label="数组"></div>
      <p id="note"></p>
      <output id="result" aria-label="排序结果"></output>
      <div class="timeline">
        <input id="seek" type="range" min="0" step="1" value="0" aria-label="回看任意步骤">
        <span id="counter"></span>
      </div>
      <div class="row controls">
        <div class="group">
          <button id="play">
            <svg id="playIcon" aria-hidden="true" width="14" height="14" viewBox="0 0 14 14" fill="currentColor"><path d="M2 1v12l11-6z"/></svg>
            <svg id="pauseIcon" aria-hidden="true" width="14" height="14" viewBox="0 0 14 14" fill="currentColor"><path d="M2 1h4v12H2zM9 1h4v12H9z"/></svg>
            <span id="playText">播放</span>
          </button>
          <button id="step">单步</button><button id="reset">重置</button>
        </div>
        <label>速度
          <select id="speed">
            <option value="0.5">0.5×</option><option value="1" selected>1×</option>
            <option value="2">2×</option><option value="4">4×</option><option value="8">8×</option>
          </select>
        </label>
      </div>
    </section>
    <aside>
      <h2 id="method"></h2>
      <p id="intro"></p>
      <div id="traits"></div>
      <div class="source">
        <div class="row"><span>Python</span><span id="line"></span></div>
        <div id="code" aria-label="Python 代码"></div>
      </div>
    </aside>
  </div>
</main>
<script>
"use strict";
const lesson = __LESSON__;

// A frame records one value comparison or one exchange. Scrubbing never reruns a partial sort.
function trace(method, input) {
  const a = [...input], frames = [];
  let comparisons = 0, swaps = 0;
  function record(kind, line, pair, note) {
    frames.push({values:[...a], comparisons, swaps, kind, line, pair, note});
  }
  function compare(i, j, line, decision) {
    comparisons++;
    const op = a[i] < a[j] ? " < " : a[i] === a[j] ? " = " : " > ";
    record("compare", line, [i, j], a[i] + op + a[j] + "，" + decision + "。");
  }
  function swap(i, j, line) {
    swaps++;
    const note = "交换 " + a[i] + " 和 " + a[j] + " 的位置。";
    [a[i], a[j]] = [a[j], a[i]];
    record("swap", line, [i, j], note);
  }
  record("ready", 2, [], "点击播放，或用单步查看每次比较和交换。");
  if (method === "bubble") {
    for (let end = a.length - 1; end > 0; end--) {
      for (let j = 0; j < end; j++) {
        compare(j, j + 1, 5, a[j] > a[j + 1] ? "左边更大，下一步交换" : "顺序正确，保持原位");
        if (a[j] > a[j + 1]) swap(j, j + 1, 6);
      }
    }
  } else if (method === "insertion") {
    for (let i = 1; i < a.length; i++) {
      for (let j = i; j > 0; j--) {
        compare(j - 1, j, 5, a[j - 1] > a[j] ? "把较小的值向左移一位" : "当前元素已找到插入位置");
        if (a[j - 1] <= a[j]) break;
        swap(j - 1, j, 6);
      }
    }
  } else if (method === "selection") {
    for (let i = 0; i < a.length - 1; i++) {
      let k = i;
      for (let j = i + 1; j < a.length; j++) {
        compare(j, k, 6, a[j] < a[k] ? "最小值更新为 " + a[j] : "最小值仍为 " + a[k]);
        if (a[j] < a[k]) k = j;
      }
      if (k !== i) swap(i, k, 9);
    }
  } else {
    throw new Error("未知排序算法");
  }
  record("done", lesson.code[method].split("\n").length, [], "排序完成，结果按从小到大排列。");
  return frames;
}

const tips = {
  bubble: ["从左到右比较相邻元素，左边较大时交换。每轮把尚未排好的最大值送到右端。", "稳定"],
  insertion: ["从第二个元素开始，把当前元素向左交换，直到它在前面的有序区间中找到位置。", "稳定"],
  selection: ["从尚未排序的区间里选出最小值，把它换到区间的最左端。每轮至多交换一次。", "不稳定"]
};
const byId = id => document.getElementById(id);
const algorithm = byId("algorithm"), seek = byId("seek"), speed = byId("speed");
const source = byId("code"), bars = byId("bars");
const sample = [...lesson.sample];
let frames, index, timer = null;
algorithm.value = lesson.initial;
for (const i of sample.keys()) {
  const bar = document.createElement("div"), label = document.createElement("small");
  label.textContent = i;
  bar.dataset.index = i;
  bar.setAttribute("role", "listitem");
  bar.append(document.createElement("b"), label);
  bars.append(bar);
}

function show(position, play = false) {
  clearTimeout(timer);
  timer = null;
  const prev = frames[index];
  index = position;
  const frame = frames[index];
  const done = frame.kind === "done", playing = play && !done;
  document.body.dataset.state = done ? "done" : playing ? "playing" : index ? "paused" : "ready";
  byId("phase").textContent = {ready:"准备就绪", compare:"比较", swap:"交换", done:"已完成"}[frame.kind];
  byId("playText").textContent = done ? "重播" : playing ? "暂停" : index ? "继续" : "播放";
  byId("step").disabled = done;
  byId("counter").textContent = index + " / " + (frames.length - 1);
  seek.value = index;
  byId("comparisons").textContent = frame.comparisons;
  byId("swaps").textContent = frame.swaps;
  byId("note").textContent = frame.note;
  byId("result").textContent = done ? frame.values.join("  ·  ") : "";
  byId("line").textContent = "第 " + frame.line + " 行";
  Array.from(source.children).forEach(line => {
    line.classList.toggle("active", Number(line.dataset.line) === frame.line);
  });
  frame.values.forEach((value, i) => {
    const bar = bars.children[i];
    bar.className = frame.pair.includes(i) ? "bar " + frame.kind : "bar";
    bar.dataset.value = value;
    bar.setAttribute("aria-label", "下标 " + i + "，值 " + value);
    bar.style.height = value + "%";
    bar.firstElementChild.textContent = value;
    // Move the values and their bars together. Indices stay on the baseline.
    for (const animation of bar.getAnimations({subtree:true})) animation.cancel();
    if (prev && prev !== frame && frame.kind === "swap" && frame.pair.includes(i)
        && prev === frames[index - 1] && !matchMedia("(prefers-reduced-motion: reduce)").matches) {
      const from = bars.children[frame.pair.find(j => j !== i)];
      const start = "translateX(" + (from.offsetLeft - bar.offsetLeft) + "px)";
      const timing = {duration:Math.min(270, 350 / Number(speed.value)), easing:"ease-in-out"};
      bar.animate([{transform:start}, {transform:"none"}], timing);
      bar.lastElementChild.animate([{transform:"translateX(" + (bar.offsetLeft - from.offsetLeft) + "px)"},
                                    {transform:"none"}], timing);
    }
  });
  if (playing) timer = setTimeout(() => show(index + 1, true), 440 / Number(speed.value));
}

function prepare() {
  const method = algorithm.value;
  frames = trace(method, sample);
  index = 0;
  seek.max = frames.length - 1;
  byId("method").textContent = algorithm.selectedOptions[0].textContent;
  byId("intro").textContent = tips[method][0];
  byId("traits").textContent = "最坏时间复杂度 O(n²)  ·  " + tips[method][1];
  source.replaceChildren();
  lesson.code[method].split("\n").forEach((text, i) => {
    const row = document.createElement("div");
    row.dataset.line = i + 1;
    row.textContent = text;
    source.append(row);
  });
  show(0);
}

algorithm.onchange = prepare;
byId("reset").onclick = () => show(0);
byId("step").onclick = () => show(index + 1);
byId("play").onclick = () => {
  if (timer !== null) show(index);
  else show(index === frames.length - 1 ? 0 : index + 1, true);
};
seek.oninput = () => show(Number(seek.value));
speed.onchange = () => show(index, timer !== null);
byId("shuffle").onclick = () => {
  for (let i = sample.length - 1; i > 0; i--) {
    const j = Math.floor(Math.random() * (i + 1));
    [sample[i], sample[j]] = [sample[j], sample[i]];
  }
  prepare();
};
prepare();
if (typeof location !== "undefined" && location.hash === "#play") show(1, true);
</script>
</body>
</html>
"""
