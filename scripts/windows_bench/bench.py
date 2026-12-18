"""Offline benchmark of guard + Live pump. Run from repository root."""

import platform
import statistics
import subprocess
import sys
import types
from pathlib import Path

from PIL import Image, ImageDraw
from freefall.capture import encode_jpeg
from freefall.types import Frame
import freefall.privacy as privacy
import freefall.live.agent as live

__all__ = ["REF", "Frame", "live", "privacy", "fixture", "frames", "stats", "original"]


REF = "4ddb9ab5ba59b7576f63ae4d8a7423344bd25bee"
N = 24


def original(module):
    path = "src/" + module.__name__.replace(".", "/") + ".py"
    source = subprocess.check_output(["git", "show", REF + ":" + path])
    name = module.__name__ + "_before"
    before = types.ModuleType(name)
    before.__package__ = module.__package__
    sys.modules[name] = before
    exec(compile(source, path, "exec"), vars(before))
    return before


def fixture(width, height):
    x, y = width // 8, height // 8
    rect = [x, y, width - x * 2, height - y * 2]
    im = Image.new("RGB", (width, height))
    draw = ImageDraw.Draw(im)
    draw.rectangle((x, y, width - x, height - y), fill="#f4f6fd")
    draw.rectangle((x, y, width - x, y + 50), fill="#142030")
    draw.text((x + 30, y + 14), "Offline test window", fill="white", font_size=20)
    for row in range(y + 75, height - y - 60, 24):
        draw.text(
            (x + 30, row),
            f"Line {row}       Price        128.00      Status   Running     B-461   10/06/2026",
            fill="#334579",
            font_size=17,
        )
    a = encode_jpeg(im, quality=80)
    draw.rectangle((x + 180, y + 95, x + 350, y + 171), fill="#196cb1")
    b = encode_jpeg(im, quality=80)
    return rect, (a, b)


def frames(w, h, pair, case):
    for i in range(N + 1):
        which = {"heartbeat": 0, "changed": i % 2, "mixed": (i // 2) % 2}[case]
        # Include a full byte comparison even if the server normally shares bytes.
        data = memoryview(pair[which]).tobytes()
        yield Frame(data, w, h, i, seq=i + 1)


def stats(samples):
    return {
        "mean_ms": round(statistics.mean(samples) / 1e6, 6),
        "median_ms": round(statistics.median(samples) / 1e6, 6),
        "p95_ms": round(statistics.quantiles(samples, n=20, method="inclusive")[18] / 1e6, 6),
    }


def output_path(name):
    directory = Path(".scratch/win-review/backend")
    directory.mkdir(parents=True, exist_ok=True)
    return directory / f"{name}-replay-{platform.python_version()}.json"
