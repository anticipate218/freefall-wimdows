"""Offline result exports. No desktop, Office installation, model or microphone required."""

import threading
from concurrent.futures import ThreadPoolExecutor
from xml.etree import ElementTree
from zipfile import ZipFile

import pytest

from freefall import win_exports as exports
from freefall import win_system

RESULTS = [
    (
        "磁盘空间",
        win_system._format("disk", "", "C 600000000 8000000000\nE 1100000000 2000000000".encode())
        + "\nPowerShell · 0.21 秒",
    ),
    ("物理内存", win_system._format("memory", "", b"1048576 4194304")),
    ("版本", "Windows 11 · 版本 10.0.26100"),
    ("说明", "文本 <script>alert('hi')</script> & 中文\n=1+1\n@SUM(1,2)\n_x000D_"),
]


def write(directory, kind, title="任务结果", sections=RESULTS):
    return exports.create(directory, kind, title, sections, threading.Event())


def test_excel_extracts_only_checked_measurements(tmp_path):
    path = write(tmp_path, "xlsx")
    with ZipFile(path) as archive:
        assert archive.testzip() is None
        for name in archive.namelist():
            assert b'TargetMode="External"' not in archive.read(name)
            ElementTree.fromstring(archive.read(name))
        sheet = ElementTree.fromstring(archive.read("xl/worksheets/sheet1.xml"))
    assert sheet.find(".//{*}f") is None
    assert sheet.find(".//{*}dataBar") is not None
    cells = {cell.attrib["r"]: cell for cell in sheet.findall(".//{*}c")}
    assert "".join(cells["B3"].itertext()) == "C 盘"
    assert cells["C3"].findtext("{*}v") == "0.6"
    assert cells["D3"].findtext("{*}v") == "7.5"
    assert cells["E3"].findtext("{*}v") == "0.92"
    assert cells["E6"].findtext("{*}v") == "0.75"
    assert cells["F9"].attrib["t"] == "inlineStr" and "".join(cells["F9"].itertext()) == "=1+1"
    assert "".join(cells["F11"].itertext()) == "_x005F_x000D_"


def test_excel_non_measurement_cells_stay_literal(tmp_path):
    path = write(
        tmp_path, "xlsx", "=1+1", [("=cmd", "E 盘可用 11.0 / 3.0 GiB · 已用 0%\nC 盘可用 0.0 / 1.0 GiB · 已用 999%")]
    )
    with ZipFile(path) as archive:
        sheet = ElementTree.fromstring(archive.read("xl/worksheets/sheet1.xml"))
        assert sheet.find(".//{*}dataBar") is None
        assert all(cell.attrib.get("t") == "inlineStr" for cell in sheet.findall(".//{*}c"))


def test_docx_keeps_headings_and_body(tmp_path):
    with ZipFile(write(tmp_path, "docx")) as archive:
        assert archive.testzip() is None
        document = ElementTree.fromstring(archive.read("word/document.xml"))
    body = "".join(document.itertext())
    for name, section in RESULTS:
        assert name in body and all(line in body for line in section.splitlines())


def test_page_wraps_escaped_content_and_safe_bars(tmp_path):
    page = write(tmp_path, "html", "</title><script>").read_text(encoding="utf8")
    assert "<script" not in page and "&lt;script&gt;" in page
    assert "default-src 'none'" in page
    assert page.count('class="bar"') == 3 and "width:92%" in page and "width:75%" in page
    assert "PowerShell · 0.21 秒" in page and "Windows 11" in page


@pytest.mark.parametrize("title", ["CON", "COM1", "LPT²", r"..\..\demo.exe", "E:/test/abc", "?./", "报告🎼"])
def test_filename_is_never_a_path(tmp_path, title):
    path = write(tmp_path, "txt", title)
    assert path.parent == tmp_path and path.suffix == ".txt"
    assert path.stem.upper() not in {"CON", "COM1", "LPT2"}
    assert path.read_text(encoding="utf-8-sig").startswith(title + "\n\n")
    assert RESULTS[0][1] in path.read_text(encoding="utf-8-sig")


@pytest.mark.parametrize(
    ("kind", "sections"),
    [
        ("txt", []),
        ("xlsx", [("标题", "")]),
        ("docx", [("标题", "\x00")]),
        ("exe", RESULTS),
        ("../bad", RESULTS),
        ("xlsx", [("结果", "🎼" * 16384)]),
    ],
)
def test_invalid_request_leaves_no_files(tmp_path, kind, sections):
    with pytest.raises(ValueError):
        write(tmp_path, kind, sections=sections)
    assert not list(tmp_path.iterdir())


def test_concurrent_saves_do_not_replace_files(tmp_path):
    first = tmp_path / "任务结果.txt"
    first.write_bytes(b"original")
    with ThreadPoolExecutor(max_workers=4) as pool:
        paths = list(pool.map(lambda _: write(tmp_path, "txt"), range(8)))
    assert first.read_bytes() == b"original"
    assert len(set(paths)) == 8 and len(list(tmp_path.iterdir())) == 9


def test_cancel_during_disk_flush(tmp_path, monkeypatch):
    cancel = threading.Event()
    monkeypatch.setattr(exports.os, "fsync", lambda _: cancel.set())
    with pytest.raises(InterruptedError):
        exports.create(tmp_path, "txt", "结果", RESULTS, cancel)
    assert not list(tmp_path.iterdir())


def test_cancel_before_render(tmp_path):
    cancel = threading.Event()
    cancel.set()
    with pytest.raises(InterruptedError):
        exports.create(tmp_path, "xlsx", "结果", RESULTS, cancel)
    assert not list(tmp_path.iterdir())
