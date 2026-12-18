"""Draw the floating companion without fonts, asset files or a Tk display."""

from __future__ import annotations

import math
from functools import lru_cache

from PIL import Image, ImageDraw, ImageOps

_ACCENT = {"standby": "#80e6ff", "listening": "#61ffcd", "busy": "#8ebaff", "error": "#ff9b85"}


@lru_cache(maxsize=24)
def _gradient(top: str, middle: str, bottom: str) -> Image.Image:
    """Share the small colour ramps across all frame sizes and poses."""
    return ImageOps.colorize(Image.linear_gradient("L").crop((0, 0, 1, 256)), top, bottom, middle)


@lru_cache(maxsize=4)
def _outline(size: int, side: int, rim: tuple[int, int, int, int]) -> Image.Image:
    """Rasterise the fixed outline once per size, independently of the moving face."""
    disk = Image.new("L", (side, side))
    ImageDraw.Draw(disk).ellipse(rim, fill=255)
    return disk.resize((size, size), Image.Resampling.LANCZOS)


def render(size: int = 80, state: str = "standby", phase: int = 0) -> Image.Image:
    """Return a square RGBA frame. The twelve-frame cycle blinks on frame 11."""
    if size <= 0 or state not in _ACCENT:
        raise ValueError("Expected a positive avatar size and a known companion state")
    phase %= 12
    angle = phase * math.tau / 12
    accent = _ACCENT[state]
    # Work in a 128-unit square, with at least 3x supersampling for small eyes.
    scale = max(2, (size * 3 + 127) // 128)
    side = 128 * scale
    image = _gradient("#375779", "#122642", "#060e20").resize((side, side), Image.Resampling.NEAREST)
    pen = ImageDraw.Draw(image)
    rim = (2 * scale, 2 * scale, side - 2 * scale - 1, side - 2 * scale - 1)
    standby = state == "standby"
    pen.ellipse(rim, outline="#6489ad" if standby else accent, width=scale * (2 if standby else 3))
    if state == "busy":
        # Tapered sweep with a bright leading edge, visible even in greyscale.
        tip = phase * 30 - 45
        for a, b, colour, width in ((-124, -84, "#4282ee", 3), (-84, -40, accent, 5), (-40, 0, "#ffffff", 7)):
            pen.arc(rim, tip + a, tip + b, colour, width=width * scale)
    elif state == "listening":
        extent = 24 + round(10 * math.sin(2 * angle))
        for centre in (0, 180):
            pen.arc(rim, centre - extent, centre + extent, accent, width=5 * scale)
    elif standby:
        pen.arc(rim, 203, 316, "#c1edff", width=scale * 2)

    lift = round((2 if standby else 1) * scale * math.sin(angle))

    def box(left, top, right, bottom):
        return (left * scale, top * scale - lift, right * scale - 1, bottom * scale - lift - 1)

    def pill(left, top, right, bottom, radius, fill):
        bounds = box(left, top, right, bottom)
        if isinstance(fill, str):
            pen.rounded_rectangle(bounds, radius * scale, fill=fill)
            return
        mask = Image.new("L", ((right - left) * scale, (bottom - top) * scale))
        ImageDraw.Draw(mask).rounded_rectangle((0, 0, mask.width - 1, mask.height - 1), radius * scale, fill=255)
        image.paste(_gradient(*fill).resize(mask.size, Image.Resampling.NEAREST), bounds[:2], mask)

    # Distinct silhouettes communicate the mode without relying on colour.
    if state == "listening":
        for i, x in enumerate(range(46, 83, 9)):
            height = 6 + round(3 * math.cos(angle + (i - 2) * 1.3))
            pill(x - 3, 20 - height, x + 3, 20 + height, 3, accent)
    elif state == "error":
        pill(60, 9, 68, 22, 4, accent)
        pill(61, 24, 67, 30, 3, accent)
    else:
        x = 64 + round(4 * math.cos(angle))
        pen.line(((64 * scale, 35 * scale - lift), (x * scale, 21 * scale - lift)), "#cadaf5", 4 * scale)
        bulb = ("#fff4e2", "#ffb78d", "#c56d54") if standby else ("#f5ffff", accent, "#3e66bc")
        pill(x - 8, 11, x + 8, 27, 8, bulb)
        pill(x - 5, 14, x, 18, 2, "#ffffff")

    # A porcelain shell with illuminated ear pads and an inset glass visor.
    pill(12, 56, 116, 82, 12, ("#f6ffff", accent, "#406d9f"))
    pill(18, 37, 110, 110, 33, "#070f22")
    pill(18, 32, 110, 105, 33, ("#ffffff", "#e2f0ff", "#7095c7"))
    pill(20, 32, 108, 100, 31, ("#ffffff", "#f6fbff", "#b9d5f7"))
    pill(25, 41, 103, 94, 25, ("#8baace", "#a6bcd7", "#f6ffff"))
    pill(26, 44, 102, 92, 23, ("#193755", "#081428", "#13283f"))
    pen.arc(box(30, 47, 98, 80), 195, 264, "#4c6f94", 2 * scale)

    gaze = round(4 * math.sin(angle)) if state == "busy" else 0
    for x in (47 + gaze, 81 + gaze):
        if phase == 11:
            pill(x - 7, 65, x + 7, 69, 2, accent)
        else:
            pill(x - 7, 54, x + 7, 76, 7, "#25435b")
            pill(x - 6, 55, x + 6, 75, 6, ("#eaffff", accent, accent))
            pill(x - 4, 57, x + 1, 62, 2, "#ffffff")
    if state == "error":
        pen.arc(box(55, 76, 73, 92), 205, 335, accent, 3 * scale)
    elif state == "busy":
        for i, x in enumerate((57, 64, 71)):
            pill(x - 2, 77, x + 2, 81, 2, "#ffffff" if i == phase // 4 else accent)
    else:
        pen.arc(box(55, 65, 73, 82), 25, 155, accent, 4 * scale)
        pill(34, 74, 43, 79, 3, "#ffac9e")
        pill(85, 74, 94, 79, 3, "#ffac9e")

    frame = image.resize((size, size), Image.Resampling.LANCZOS)
    frame.putalpha(_outline(size, side, rim))
    return frame
