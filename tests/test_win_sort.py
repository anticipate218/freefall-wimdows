"""Offline checks on the actual files produced by the Windows sorting task."""

import itertools
import runpy
import shutil
import subprocess
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from threading import Event

import pytest

from freefall import win_sort


@pytest.mark.parametrize(
    ("request_text", "method"),
    [
        ("做个小的排序算法并可视化", "bubble"),
        ("插入排序", "insertion"),
        ("选择排序", "selection"),
        ("INSERTION SORT", "insertion"),
        ("Selection sort", "selection"),
    ],
)
def test_standalone_pair(tmp_path, request_text, method, capsys):
    progress = []
    path = win_sort.create(tmp_path, request_text, Event(), progress.append)
    assert progress and path == tmp_path / "排序实验室.html"
    page = path.read_text(encoding="utf-8")
    assert 'lang="zh-CN"' in page and "default-src 'none'" in page
    assert f'"initial": "{method}"' in page
    assert "http:" not in page and "https:" not in page
    script = path.with_suffix(".py")
    assert f"print({method}_sort(" in script.read_text(encoding="utf-8")
    runpy.run_path(str(script), run_name="__main__")
    assert capsys.readouterr().out.strip() == "[16, 27, 35, 42, 53, 64, 73, 81, 92]"


def test_python_algorithms_return_sorted_copies(tmp_path):
    path = win_sort.create(tmp_path, "排序", Event(), print)
    functions = runpy.run_path(str(path.with_suffix(".py")))
    for name in ("bubble_sort", "insertion_sort", "selection_sort"):
        for size in range(6):
            for values in itertools.product((-1, 0, 9), repeat=size):
                original = list(values)
                result = functions[name](original)
                assert result == sorted(values)
                assert original == list(values) and original is not result


def test_request_never_enters_source_or_html(tmp_path):
    first = win_sort.create(tmp_path, "插入排序", Event(), print)
    second = win_sort.create(
        tmp_path, "插入排序 </script><script>throw Error()</script> \nraise Exception()", Event(), print
    )
    assert first.read_bytes() == second.read_bytes()
    assert first.with_suffix(".py").read_bytes() == second.with_suffix(".py").read_bytes()


def test_concurrent_writes_respect_existing_siblings(tmp_path):
    one = tmp_path / "排序实验室.html"
    two = tmp_path / "排序实验室 (2).py"
    one.write_bytes(b"first")
    two.write_bytes(b"second")
    with ThreadPoolExecutor(max_workers=4) as pool:
        tasks = [pool.submit(win_sort.create, tmp_path, "排序", Event(), print) for _ in range(8)]
        pages = {job.result() for job in tasks}
    assert len(pages) == 8
    assert one.read_bytes() == b"first" and two.read_bytes() == b"second"
    assert set(tmp_path.iterdir()) == {one, two} | pages | {page.with_suffix(".py") for page in pages}


@pytest.mark.parametrize("phase", ["before", ".py", ".html"])
def test_cancellation_leaves_no_half_pair(tmp_path, phase, monkeypatch):
    event = Event()
    if phase == "before":
        event.set()
    original = Path.open

    def interrupt(self, *args, **kwargs):
        handle = original(self, *args, **kwargs)
        if self.suffix == phase:
            event.set()
        return handle

    monkeypatch.setattr(Path, "open", interrupt)
    with pytest.raises(InterruptedError):
        win_sort.create(tmp_path, "排序", event, print)
    assert not list(tmp_path.iterdir())


def test_concurrent_page_creation_during_save(tmp_path, monkeypatch):
    original = Path.open
    other = tmp_path / "排序实验室.html"

    def race(self, mode="r", *args, **kwargs):
        if self == other and mode.startswith("x"):
            with original(other, "xb") as f:
                f.write(b"someone else")
        return original(self, mode, *args, **kwargs)

    monkeypatch.setattr(Path, "open", race)
    path = win_sort.create(tmp_path, "排序", Event(), print)
    assert other.read_bytes() == b"someone else"
    assert path == tmp_path / "排序实验室 (2).html"
    assert set(tmp_path.iterdir()) == {other, path, path.with_suffix(".py")}


def test_rollback_does_not_remove_a_replacement(tmp_path, monkeypatch):
    script = tmp_path / "排序实验室.py"
    replacement = tmp_path / "another.py"
    replacement.write_bytes(b"my own work")
    original = Path.open

    def fail(self, mode="r", *args, **kwargs):
        if self.suffix == ".html" and mode.startswith("x"):
            replacement.replace(script)
            raise OSError("cannot save page")
        return original(self, mode, *args, **kwargs)

    monkeypatch.setattr(Path, "open", fail)
    with pytest.raises(OSError, match="cannot save page"):
        win_sort.create(tmp_path, "排序", Event(), print)
    assert script.read_bytes() == b"my own work"


def test_javascript_trace(tmp_path):
    node = shutil.which("node")
    if not node:
        pytest.skip("Node.js is required to test the embedded script")
    path = win_sort.create(tmp_path, "排序", Event(), print)
    page = path.read_text(encoding="utf-8")
    script = page.split("<script>")[1].split("</script>")[0]
    subprocess.run([node, "--check", "-"], input=script.encode(), check=True, timeout=15)
    checks = r"""
const assert = require("node:assert/strict");
for (const method of ["bubble", "insertion", "selection"]) {
  const code = lesson.code[method].split("\n");
  for (const input of [[], [0], [2, 2], [1, 2, 3], [3, 2, 1], [-8, 5, 0, 5, -9], lesson.sample]) {
    const original = [...input];
    const steps = trace(method, input);
    assert.deepEqual(input, original);
    assert.equal(steps[0].kind, "ready");
    assert.equal(steps.at(-1).kind, "done");
    assert.deepEqual(steps.at(-1).values, [...original].sort((a,b) => a-b));
    assert.equal(code[steps.at(-1).line - 1].trim(), "return a");
    let comparisons = 0, swaps = 0;
    for (const step of steps) {
      const [i,j] = step.pair;
      if (step.kind === "compare") {
        comparisons++;
        assert.match(code[step.line - 1], /[<>]/);
      }
      if (step.kind === "swap") {
        swaps++;
        [original[i], original[j]] = [original[j], original[i]];
        assert.match(code[step.line - 1], /\] = a\[/);
      }
      assert.deepEqual(step.values, original);
      assert.equal(step.comparisons, comparisons);
      assert.equal(step.swaps, swaps);
    }
  }
  const descending = trace(method, [3, 2, 1]).at(-1);
  assert.equal(descending.comparisons, 3);
  assert.equal(descending.swaps, method === "selection" ? 1 : 3);
}
"""
    subprocess.run([node, "-"], input=(script.split("const tips =")[0] + checks).encode(), check=True, timeout=15)
