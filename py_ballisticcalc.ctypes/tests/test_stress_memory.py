"""Create / integrate / destroy churn of the ctypes engine, and the trajectory sequence, 25000 times.

Mirrors ``py_ballisticcalc.exts/tests/test_cython_stress_memory.py`` (layer 2 and 4: engine churn with an RSS drift check;
the cheapest wrapper calls 25000 times). Opt-in like the exts ones (``pytest -m stress``; the package's pytest
configuration deselects ``stress``). What Python can see is measured here: the native heap is the job of the ASan/LSan run.
Besides the memory, the test counts the native calls: every engine that was created is destroyed, once.
"""

from __future__ import annotations

import gc

import pytest
from _lazy import lazy

from py_ballisticcalc.drag_model import DragModel
from py_ballisticcalc.drag_tables import TableG7
from py_ballisticcalc.munition import Ammo, Weapon
from py_ballisticcalc.shot import Shot
from py_ballisticcalc.trajectory_data import TrajFlag
from py_ballisticcalc.unit import Distance, Velocity

resource = pytest.importorskip("resource")  # POSIX only: the memory stress test is skipped on Windows
tracemalloc = pytest.importorskip("tracemalloc")  # PyPy has no _tracemalloc

native = lazy("py_ballisticcalc_ctypes._native")

pytestmark = pytest.mark.stress

CALLS = 25_000
MIB = 1024 * 1024


def _shot() -> Shot:
    return Shot(ammo=Ammo(dm=DragModel(0.31, TableG7), mv=Velocity.FPS(2790.0)), weapon=Weapon())


def _rss_bytes() -> int:
    try:
        with open("/proc/self/statm") as fh:
            return int(fh.read().split()[1]) * resource.getpagesize()
    except OSError:  # not Linux: the peak is what there is
        peak = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
        return peak if peak > 10**8 else peak * 1024  # macOS counts bytes, Linux kilobytes


def test_create_integrate_destroy_loop(G, spy):
    spy.count_lifecycle()
    shot = _shot()
    cls = native.NativeRK4IntegrationEngine

    def one(i: int) -> None:
        eng = cls({})
        eng.integrate(shot, Distance.Foot(100), Distance.Foot(50), filter_flags=TrajFlag.RANGE)
        if i % 2:
            eng.close()  # explicit, and the finalizer must stay quiet afterwards
        # else: the engine is collected at the end of the call (its finalizer destroys the handle)

    for i in range(2_000):  # warm up the allocator and the per-process caches before the baseline
        one(i)
    gc.collect()
    baseline = _rss_bytes()
    for i in range(CALLS):
        one(i)
    gc.collect()
    growth = _rss_bytes() - baseline

    assert spy.created == CALLS + 2_000
    assert len(spy.destroyed) == spy.created, "an engine was not destroyed"
    assert None not in spy.destroyed
    assert growth < 16 * MIB, f"RSS grew by {growth / MIB:.1f} MiB over {CALLS} engines"


def test_traj_seq_append_loop(G):
    seq = native.NativeBaseTrajSeq()
    gc.collect()
    baseline = _rss_bytes()
    for _ in range(CALLS):
        s = native.NativeBaseTrajSeq()
        s.append(0.0, 0.0, 0.0, 0.0, 1.0, 0.0, 0.0, 1.0)
        s[0]
    gc.collect()
    assert _rss_bytes() - baseline < 16 * MIB
    del seq


def test_python_side_does_not_retain_objects_over_the_loop(G):
    eng = native.NativeRK4IntegrationEngine({})
    shot = _shot()
    for _ in range(200):  # warm up
        eng.integrate(shot, Distance.Foot(100), Distance.Foot(50), filter_flags=TrajFlag.RANGE)
    gc.collect()
    tracemalloc.start()
    try:
        before = tracemalloc.take_snapshot()
        for _ in range(CALLS):
            eng.integrate(shot, Distance.Foot(100), Distance.Foot(50), filter_flags=TrajFlag.RANGE)
        gc.collect()
        after = tracemalloc.take_snapshot()
    finally:
        tracemalloc.stop()
    growth = sum(s.size_diff for s in after.compare_to(before, "filename") if "py_ballisticcalc" in str(s.traceback))
    assert growth < 2 * MIB, f"{growth / MIB:.2f} MiB retained by the package's modules after {CALLS} integrations"
