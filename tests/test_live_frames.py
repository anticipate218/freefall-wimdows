"""Synthetic window frames only. Check the bytes, crops and privacy decisions."""

import asyncio
from io import BytesIO
from unittest.mock import AsyncMock, Mock, patch

import pytest
from PIL import Image

from freefall.live.agent import LiveAgent, diff_box
from freefall.privacy import FrameGuard, _lit_outside_rects
from freefall.types import Frame


def jpeg(size=(320, 160), box=None, mode="RGB"):
    im = Image.new(mode, size, "black")
    if box:
        im.paste("white", box)
    buf = BytesIO()
    im.save(buf, "JPEG")
    return buf.getvalue()


def pump(frames, accepted=None, *, held=False):
    async def run():
        s = Mock(frames_held=1 if held else None)
        s.ring.wait_for = AsyncMock(side_effect=frames)
        # A timeout (None) leaves the most recent frame in the ring.
        newest = []
        last = None
        for f in frames:
            if f is not None:
                last = f
            newest.append(last)
        s.ring.newest.side_effect = newest
        backend = Mock(prefers_crops=True, idle_s=70)
        backend.send_frame = AsyncMock(return_value=True, side_effect=accepted)
        agent = LiveAgent(s, backend, None, None)
        agent.frame_gap = lambda: 0
        with pytest.raises(StopAsyncIteration):
            await agent._frames()
        return agent.metrics, [call.args[0] for call in backend.send_frame.await_args_list]

    return asyncio.run(run())


def test_live_compares_against_last_successful_send():
    a = jpeg()
    b = jpeg(box=(144, 72, 176, 104))
    inputs = [a, bytes(bytearray(a)), b, b, b, a]
    # A skipped ring entry can make changed=False even for a frame the model hasn't seen.
    frames = [Frame(data, 320, 160, i, seq=i, changed=False) for i, data in enumerate(inputs, 1)]
    with patch.object(Image, "open", wraps=Image.open) as decode:
        metrics, sent = pump(frames, accepted=[True, False, True, True])
    assert decode.call_count == 4
    assert [f.seq for f in sent] == [1, 3, 4, 6]
    assert sent[1].jpeg == sent[2].jpeg
    assert sent[1].meta["crop"] == sent[2].meta["crop"] == sent[3].meta["crop"]
    assert (metrics.frames_sent, metrics.frames_skipped) == (3, 2)


def test_live_ignores_bad_and_visually_equal_frames_but_sends_resized_frames():
    a = Frame(jpeg(), 320, 160, 0, seq=1)
    bad = Frame(b"bad jpeg", 320, 160, 1, seq=2)
    gray = Frame(jpeg(mode="L"), 320, 160, 2, seq=3)
    bigger = Frame(jpeg((640, 320)), 640, 320, 3, seq=4)
    metrics, sent = pump([a, bad, gray, bigger])
    assert sent == [a, bigger]
    assert metrics.frames_skipped == 1 and metrics.crops_sent == 0


@pytest.mark.parametrize("held", [False, True])
def test_live_heartbeat_does_not_change_idle_keepalive_rules(held):
    a = Frame(jpeg(), 320, 160, 0, seq=1)
    b = Frame(a.jpeg, 320, 160, 1, seq=2)
    with patch.object(Image, "open", wraps=Image.open) as decode:
        metrics, sent = pump([a, b, None], held=held)
    assert decode.call_count == 1
    assert sent == ([a] if held else [a, b])
    assert metrics.frames_skipped == 1


@pytest.mark.parametrize("accepted", [True, False])
@pytest.mark.parametrize("size", [(320, 160), (640, 320)])
def test_live_keepalive_rebases_only_on_success(accepted, size):
    a = Frame(jpeg(), 320, 160, 0, seq=1)
    b = Frame(jpeg(size, box=(144, 72, 176, 104)), *size, 1, seq=2)
    back = Frame(a.jpeg, 320, 160, 2, seq=3)
    # The first B was declined. A return to A matters only if the full B retry succeeded.
    with patch.object(Image, "open", wraps=Image.open) as decode:
        _, sent = pump([a, b, None, back], accepted=[True, False, accepted, True])
    assert [f.seq for f in sent] == ([1, 2, 2, 3] if accepted else [1, 2, 2])
    assert sent[2] == b
    assert decode.call_count == (3 if accepted else 2)
    if accepted:
        assert ("crop" in sent[3].meta) == (size == (320, 160))


def test_live_keepalive_reuses_visually_equal_frame_and_ignores_corrupt_input():
    a = Frame(jpeg(), 320, 160, 0, seq=1)
    b = Frame(jpeg(mode="L"), 320, 160, 1, seq=2)
    repeat = Frame(b.jpeg, 320, 160, 2, seq=3)
    bad = Frame(b"bad jpeg", 320, 160, 3, seq=4)
    with patch.object(Image, "open", wraps=Image.open) as decode:
        _, sent = pump([a, b, None, repeat, bad, None])
    assert sent == [a, b]
    assert decode.call_count == 3


def test_live_keepalive_needs_a_first_send_and_can_retry_a_later_decline():
    a = Frame(jpeg(), 320, 160, 0, seq=1)
    b = Frame(jpeg(box=(144, 72, 176, 104)), 320, 160, 1, seq=2)
    back = Frame(a.jpeg, 320, 160, 2, seq=3)
    with patch.object(Image, "open", wraps=Image.open) as decode:
        _, sent = pump([a, None, b, back, None, None], accepted=[False, True, False, False, True])
    assert [f.seq for f in sent] == [1, 2, 3, 3, 3]
    assert sent[-2:] == [back, back]
    assert decode.call_count == 3


def test_live_diff_threshold_and_inclusive_crop_padding():
    a = Image.new("RGB", (160, 80))
    b = a.copy()
    b.paste("white", (20, 10, 32, 20))
    assert diff_box(None, a) == (1.0, (0, 0, 160, 80))
    assert diff_box(a, b) == (120 / (160 * 80), (20, 10, 33, 21))
    assert diff_box(a, b, threshold=255) == (0.0, None)


@pytest.mark.parametrize("in_place", [False, True])
def test_guard_heartbeat_rechecks_changed_geometry(in_place):
    data = jpeg(box=(40, 40, 120, 120))
    size = (320, 160)
    g = FrameGuard([[40, 40, 80, 80]], size=size)
    with patch.object(Image, "open", wraps=Image.open) as decode:
        assert g(data) and g(bytes(bytearray(data)))
        assert decode.call_count == 1 and g.passed == 2 and len(g.log) == 2
        if in_place:
            g.by_size[size][0][0] = 160
        else:
            g.learn(size, [[160, 40, 80, 80]])
        assert not g(data)
        assert decode.call_count == 2
        assert g.tripped and g.blocked == 1 and len(g.log) == 3


def test_guard_rechecks_limit_and_never_caches_mutable_data():
    outside = jpeg(box=(160, 40, 240, 120))
    g = FrameGuard([[40, 40, 80, 80]], limit=1.0)
    assert g(outside)
    g.limit = 0
    assert not g(outside) and g.tripped
    g = FrameGuard([[40, 40, 80, 80]])
    data = bytearray(jpeg())
    assert g(data)
    data[:] = outside
    assert not g(data) and g.tripped


@pytest.mark.parametrize(
    "rects,pad",
    [([], 1), ([[-3, -1, 5, 4], [1, 1, 4, 1]], 0), ([[0, 0, 7, 5]], 1), ([[2, 3, 1, 1], [5, 3, 1, 1]], 1)],
)
def test_masked_histogram_counts_only_exposed_pixels(rects, pad):
    g = Image.frombytes("L", (8, 6), bytes([0, 24, 25, 255] * 12))
    outside = [
        g.getpixel((x, y))
        for x in range(g.width)
        for y in range(g.height)
        if not any(a - pad <= x <= a + w + pad and b - pad <= y <= b + h + pad for a, b, w, h in rects)
    ]
    assert _lit_outside_rects(g, rects, pad) == sum(v > 24 for v in outside) / max(1, len(outside))
