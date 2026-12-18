"""Deterministic offline differential tests relative to 4ddb9ab."""

import asyncio
import json
import platform
import random
from io import BytesIO
from types import SimpleNamespace

from PIL import Image

from bench import REF, output_path, Frame, live, original, privacy

SEED = 48973
randomizer = random.Random(SEED)
OLD_LIVE = original(live)
OLD_PRIVACY = original(privacy)


def photograph(img):
    buf = BytesIO()
    img.save(buf, "JPEG", quality=randomizer.randint(60, 100))
    return buf.getvalue()


def verify_privacy(count=1500):
    for _ in range(count):
        w, h = randomizer.randint(1, 128), randomizer.randint(1, 130)
        gray = Image.frombytes("L", (w, h), randomizer.randbytes(w * h))
        pad = randomizer.randint(0, 16)
        rects = [
            [
                randomizer.randint(-30, 2 * w),
                randomizer.randint(-30, 2 * h),
                randomizer.randint(1, w),
                randomizer.randint(1, h),
            ]
            for _ in range(randomizer.randint(0, 7))
        ]
        expected = OLD_PRIVACY._lit_outside_rects(gray, rects, pad)
        assert privacy._lit_outside_rects(gray, rects, pad) == expected
        x, y, bw, bh = (rects or [[0, 0, w, h]])[0]
        box = (x, y, x + bw, y + bh)
        jpeg = photograph(gray.convert("RGB"))
        assert privacy.lit_outside(jpeg, box) == OLD_PRIVACY.lit_outside(jpeg, box)
        limit = randomizer.choice([1, 0.005, 0, randomizer.random()])
        new = privacy.FrameGuard(rects, limit=limit)
        old = OLD_PRIVACY.FrameGuard(rects, limit=limit)
        for i in range(4):
            if i == 2:
                changed = randomizer.choice([rects[1:], [[0, 0, 1, 1]], [[0, 0, w, h]]])
                new.learn((w, h), changed)
                old.learn((w, h), changed)
            if i == 3:
                new.limit = old.limit = randomizer.random()
            assert new(jpeg) == old(jpeg)
            assert (new.log, new.blocked, new.held, new.passed, new.tripped, new.worst) == (
                old.log,
                old.blocked,
                old.held,
                old.passed,
                old.tripped,
                old.worst,
            )
    return {"masks": count, "boxes": count, "guard_decisions": 4 * count}


async def pump(cls, stream, crops, threshold):
    class Ring:
        def __init__(self):
            self.it = iter(stream)

        async def wait_for(self, *args, **kwargs):
            self.frame = next(self.it, None)
            if self.frame is None:
                raise StopAsyncIteration
            return self.frame

        def newest(self):
            return self.frame

    calls = []

    async def send(f, note):
        calls.append((f.seq, f.width, f.height, f.jpeg, f.meta, note))
        return f.seq % 4 != 0

    backend = SimpleNamespace(prefers_crops=crops, send_frame=send)
    agent = cls(SimpleNamespace(ring=Ring()), backend, None, None, crop_below=threshold)
    agent.frame_gap = lambda: 0
    try:
        await agent._frames()
    except StopAsyncIteration:
        pass
    m = agent.metrics
    return calls, (m.frames_sent, m.frames_skipped, m.crops_sent)


async def verify_live(count=80):
    calls, observations = 0, 0
    for _ in range(count):
        stream = []
        img = Image.new("RGB", (120, 90))
        data = photograph(img)
        for i in range(1, 41):
            choice = randomizer.random()
            if choice < 0.15:
                size = randomizer.choice([(320, 180), (90, 120), (65, 38), (50, 13), (120, 90)])
                mode = randomizer.choice(["RGB", "CMYK", "L"])
                img = Image.new(mode, size, "black")
                data = photograph(img)
            elif choice < 0.6:
                x = randomizer.randrange(img.width)
                y = randomizer.randrange(img.height)
                area = (x, y, x + randomizer.randint(1, 50), y + randomizer.randint(1, 50))
                img.paste(randomizer.choice(["white", "black", "#c3d21e"]), area)
                data = photograph(img)
            elif choice < 0.65:
                data = b"invalid"
            stream.append(Frame(data, img.width, img.height, i, seq=i))
        crops = randomizer.choice([True, False])
        threshold = randomizer.choice([0.0, 0.3, 0.98, 1.1])
        old = await pump(OLD_LIVE.LiveAgent, stream, crops, threshold)
        new = await pump(live.LiveAgent, stream, crops, threshold)
        assert new == old
        calls += len(new[0])
        observations += len(stream)
    return {"traces": count, "observations": observations, "matching_send_calls": calls}


if __name__ == "__main__":
    report = {
        "baseline": REF,
        "seed": SEED,
        "python": platform.python_version(),
        "privacy": verify_privacy(),
        "live": asyncio.run(verify_live()),
    }
    print(json.dumps(report, indent=2))
    output_path("differential").write_text(json.dumps(report, indent=2), encoding="utf-8")
