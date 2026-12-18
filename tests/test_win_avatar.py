"""Headless checks for the floating button's generated artwork."""

from itertools import combinations

import pytest
from PIL import ImageChops

from freefall.win_avatar import render

STATES = ("standby", "listening", "busy", "error")


@pytest.mark.parametrize("size", [32, 65, 80, 144])
def test_round_button_has_transparent_corners_and_a_solid_face(size):
    image = render(size)
    assert image.size == (size, size)
    assert image.mode == "RGBA"
    alpha = image.getchannel("A")
    for x in (0, size - 1):
        for y in (0, size - 1):
            assert alpha.getpixel((x, y)) == 0
    assert alpha.getpixel((size // 2, size // 2)) == 255
    assert len(alpha.getcolors()) > 2  # Anti-aliased rim.


@pytest.mark.parametrize("size", [48, 62, 64, 80])
def test_states_are_distinguishable_without_colour(size):
    icons = [render(size, state).convert("L") for state in STATES]
    for a, b in combinations(icons, 2):
        # At least 3% of the entire button changes visibly even with colour removed.
        histogram = ImageChops.difference(a, b).histogram()
        assert sum(histogram[48:]) > size * size * 0.03


@pytest.mark.parametrize("state", STATES)
def test_animation_wraps_and_blinks(state):
    frame = render(state=state)
    assert frame.tobytes() == render(state=state, phase=12).tobytes()
    eyes = (23, 33, 58, 47)
    before = frame.crop(eyes).convert("L")
    blink = render(state=state, phase=11).crop(eyes).convert("L")
    assert sum(blink.histogram()[128:]) < sum(before.histogram()[128:]) / 2


@pytest.mark.parametrize("size", [48, 62, 80])
def test_motion_preserves_button_outline(size):
    outline = render(size).getchannel("A").tobytes()
    for state in STATES:
        frames = [render(size, state, phase) for phase in range(12)]
        assert all(frame.getchannel("A").tobytes() == outline for frame in frames)
        if state != "error":
            assert len({frame.tobytes() for frame in frames}) == 12


def test_invalid_inputs_raise_value_error():
    with pytest.raises(ValueError):
        render(0)
    with pytest.raises(ValueError):
        render(state="unknown")
