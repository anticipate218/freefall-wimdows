"""Offline Session.media + FrameRing + LiveAgent._frames + provider image packing."""

import asyncio
import json
import platform
import statistics
import time
from types import SimpleNamespace

from bench import REF, output_path, fixture, frames, live, original, privacy, stats
from freefall.config import Config
from freefall.server.session import HEADER, Session

OLD_LIVE = original(live)
OLD_PRIVACY = original(privacy)
SIZE = (1920, 1080)
RUNS = 4
N = 24


async def replay(old, checked, rect, batch):
    session = Session(Config(log_sessions=False, provider="fake:scripted", decider="local"))
    if checked:
        cls = OLD_PRIVACY.FrameGuard if old else privacy.FrameGuard
        session.frame_guard = cls([rect], size=SIZE)
    ring_wait = session.ring.wait_for
    it = iter(batch)
    samples = []
    sends = []
    first_send = []
    start = 0

    async def wait_for(*args, **kwargs):
        nonlocal start
        end = time.perf_counter_ns()
        if start:
            samples.append(end - start)
        msg = next(it, None)
        if msg is None:
            raise StopAsyncIteration
        start = time.perf_counter_ns()
        session.media(msg)
        return await ring_wait(*args, **kwargs)

    session.ring.wait_for = wait_for

    async def send(f, note):
        sends.append((f.seq, f.data_url(), note))
        if len(sends) == 1:
            first_send.append(time.perf_counter_ns() - start)
        return True

    backend = SimpleNamespace(prefers_crops=True, send_frame=send)
    cls = OLD_LIVE.LiveAgent if old else live.LiveAgent
    agent = cls(session, backend, None, None)
    agent.frame_gap = lambda: 0
    try:
        await agent._frames()
    except StopAsyncIteration:
        pass
    finally:
        session.tasks.close()
    assert session.ring.seq == len(batch)
    assert len(samples) == len(batch)
    if checked:
        assert session.frame_guard.passed == len(batch)
    return samples, first_send, (sends, agent.metrics.frames_skipped, agent.metrics.crops_sent)


async def main():
    rows = []
    rect, pair = fixture(*SIZE)
    for case in ["heartbeat", "changed", "mixed"]:
        batch = [HEADER.pack(1, f.t, f.seq) + f.jpeg for f in frames(*SIZE, pair, case)]
        assert len(batch) == N + 1
        for checked in (False, True):
            times = {False: [], True: []}
            first_send = {False: [], True: []}
            expected = None
            for i in range(RUNS):
                for old in [i % 2 == 0, i % 2 == 1]:
                    elapsed, first, log = await replay(old, checked, rect, batch)
                    if expected is not None:
                        assert expected == log
                    expected = log
                    times[old].extend(elapsed[1:])
                    first_send[old].extend(first)
            result = {
                "case": case,
                "optional_frame_guard": checked,
                "before": stats(times[True]),
                "after": stats(times[False]),
                "median_ratio": round(statistics.median(times[True]) / statistics.median(times[False]), 3),
                "mean_ratio": round(statistics.mean(times[True]) / statistics.mean(times[False]), 3),
                "first_send_before": stats(first_send[True]),
                "first_send_after": stats(first_send[False]),
                "matching_output": True,
                "sent_including_first_per_run": len(expected[0]),
            }
            print(json.dumps(result), flush=True)
            rows.append(result)
    report = {
        "baseline": REF,
        "python": platform.python_version(),
        "size": SIZE,
        "frames_after_first": RUNS * N,
        "method": "Synthetic private JPEGs. Time Session.media, FrameRing, LiveAgent._frames and data URL packing. Successful mock sends. Excludes capture, pacing, network, model and actions. Compare every sent URL, crop and note. Alternate old/new run order.",
        "records": rows,
    }
    output_path("pipeline").write_text(json.dumps(report, indent=2), encoding="utf-8")


if __name__ == "__main__":
    asyncio.run(main())
