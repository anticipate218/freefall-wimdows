"""End-to-end local planner tests. No user directories, apps or microphone."""

import os
import threading
from unittest.mock import Mock

import pytest

from freefall import win_tasks as tasks


@pytest.mark.parametrize(
    "text",
    [
        "我桌面的此电脑看看我的各个盘符还有多少",
        "打开我桌面的此电脑看看我的各个盘符还有多少",
        "看看各个盘符还有多少",
        "查看磁盘空间",
        "在我桌面上的此电脑里查看磁盘空间",
    ],
)
def test_local_disks(text):
    assert tasks.plan(text) == tasks.Plan("disk")


def test_terminal_variant():
    cmd = "做一个冒泡排序可视化然后在终端查看各盘剩余空间"
    assert tasks.plan(cmd) == tasks.Plan("disk", "做一个冒泡排序可视化")


@pytest.mark.parametrize(
    "text",
    [
        "不要打开排序算法可视化",
        "帮我删除文件再做一个排序",
        "做一个排序算法可视化；dir",
        "怎么做一个排序算法可视化",
        "打开排序动画？",
        "做一个排序算法然后查看磁盘空间并删除",
        "停止",
        "查看磁盘空间 && whoami",
        "运行排序\n打开软件",
        "帮我对文件排序",
    ],
)
def test_reject_partial_match(text):
    assert tasks.plan(text) is None


@pytest.mark.parametrize("text", ["做一个排序算法可视化", "制作一个插入排序动画", "写一份选择排序算法"])
def test_real_sort(tmp_path, monkeypatch, text):
    monkeypatch.setattr(tasks.win_local, "ROOT", tmp_path / "freefall")
    monkeypatch.setattr(tasks, "open_demo", pytest.fail)
    plan = tasks.plan(text)
    assert plan and plan.writes and not plan.launch
    result = tasks.run(plan, threading.Event(), lambda _: None)
    assert "排序通过" in result
    assert len(list(tmp_path.rglob("*.py"))) == 1


def test_full_sequence(tmp_path, monkeypatch):
    monkeypatch.setattr(tasks.win_local, "ROOT", tmp_path / "freefall")
    launch = Mock()
    query = Mock(return_value="磁盘")
    monkeypatch.setattr(tasks, "open_demo", launch)
    monkeypatch.setattr(tasks.win_system, "query", query)
    plan = tasks.plan("打开软件，做一个小的排序算法，并且可视化，以及操作终端写查看命令，看看各个盘符还有多少")
    assert plan.launch and plan.query == "disk"
    assert "磁盘" in tasks.run(plan, threading.Event(), lambda _: None)
    assert query.call_count == launch.call_count == 1 and launch.call_args.args[0].is_file()


def test_cancel_before_launch(tmp_path, monkeypatch):
    monkeypatch.setattr(tasks.win_local, "ROOT", tmp_path / "freefall")
    monkeypatch.setattr(tasks, "open_demo", pytest.fail)
    cancel = threading.Event()

    def report(text):
        if "正在打开" in text:
            cancel.set()

    with pytest.raises(InterruptedError):
        tasks.run(tasks.plan("打开排序算法可视化"), cancel, report)
    assert len(list(tmp_path.rglob("*.html"))) == 1


def test_replaced_source_never_runs(tmp_path, monkeypatch):
    path = tmp_path / "source.html"
    path.write_text("ok")
    path.with_suffix(".py").write_text("raise AssertionError")
    monkeypatch.setattr(tasks.subprocess, "Popen", pytest.fail)
    with pytest.raises(ValueError, match="变化"):
        tasks._verify(path, "排序", threading.Event())


def test_secrets_not_in_child_env(monkeypatch):
    monkeypatch.setenv("OPENAI_API_KEY", "fixture")
    assert "OPENAI_API_KEY" in os.environ and "OPENAI_API_KEY" not in tasks._environment()
