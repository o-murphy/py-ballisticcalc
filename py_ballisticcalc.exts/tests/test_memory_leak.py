"""Stress / integrity tests around the lifecycle of the C ABI engine and trajectory sequences.

Layers:
1. Python-side retention of repeated short integrations, via ``tracemalloc`` (three drag tables).
2. Engine create / set_shot / integrate / destroy churn with RSS drift check.
3. High-volume re-initialization with random parameters (no-crash churn).
4. 25000-call loops of the cheapest wrapper calls, for engines and trajectory sequences (tracemalloc + RSS).

The native heap is checked by the ASan/LSan job (see ``scripts/``); these tests measure what Python can see.
"""

from __future__ import annotations

import gc
import random
import statistics
import tracemalloc

import pytest

from py_ballisticcalc.drag_model import DragDataPoint, DragModel
from py_ballisticcalc.drag_tables import TableG1, TableG7
from py_ballisticcalc.munition import Ammo, Weapon
from py_ballisticcalc.shot import Shot
from py_ballisticcalc.trajectory_data import TrajFlag
from py_ballisticcalc.unit import Distance, Velocity
from py_ballisticcalc_exts import CythonizedRK4IntegrationEngine
from py_ballisticcalc_exts.traj_data import CythonizedBaseTrajSeq

pytestmark = pytest.mark.stress

CALLS = 25_000


def _shot(dm=None, mv_fps: float = 2790.0) -> Shot:
    if dm is None:
        dm = DragModel(0.31, TableG7)
    return Shot(ammo=Ammo(dm=dm, mv=Velocity.FPS(mv_fps)), weapon=Weapon())


def _short(eng, shot):
    return eng.integrate(shot, Distance.Foot(100), Distance.Foot(5), filter_flags=TrajFlag.RANGE)


def _minimal_two_point_table():
    return [DragDataPoint(0.5, 0.2), DragDataPoint(1.5, 0.18)]


def _freeze_gc():
    if hasattr(gc, "freeze"):
        try:
            gc.freeze()
        except RuntimeError:
            pass


@pytest.mark.parametrize(
    "table_variant",
    [("G7", TableG7), ("G1", TableG1), ("MIN2", _minimal_two_point_table())],
    ids=lambda p: p[0],
)
def test_short_integration_memory_growth(table_variant):
    """Repeated short integrations on one engine retain no Python-visible memory."""
    _freeze_gc()
    _, table = table_variant
    eng = CythonizedRK4IntegrationEngine({})
    shot = _shot(DragModel(0.305, table))
    for _ in range(500):
        _short(eng, shot)
    gc.collect()
    tracemalloc.start()
    snap0 = tracemalloc.take_snapshot()
    for _ in range(5):
        for _ in range(CALLS // 5):
            rows = _short(eng, shot)
            del rows
        gc.collect()
    snap1 = tracemalloc.take_snapshot()
    tracemalloc.stop()
    total_diff = sum(s.size_diff for s in snap1.compare_to(snap0, "filename"))
    assert total_diff < 1_000, f"Possible leak for table {table_variant[0]}: {total_diff} bytes retained"


def test_engine_alloc_free_churn_no_growth():
    """Create, use and drop engines with random BC / MV: no RSS drift."""
    psutil = pytest.importorskip("psutil", reason="psutil has no wheel on every platform")

    rss_samples = []
    proc = psutil.Process()
    rnd = random.Random(42)
    ITER = 2000
    SAMPLE_EVERY = 200
    for i in range(ITER):
        table = TableG7 if (i % 2) else TableG1
        dm = DragModel(0.28 + rnd.random() * 0.02, table)
        shot = _shot(dm, 2500 + rnd.randint(-40, 40))
        eng = CythonizedRK4IntegrationEngine({})
        assert len(_short(eng, shot)) > 1
        del eng
        if (i + 1) % SAMPLE_EVERY == 0:
            gc.collect()
            rss_samples.append(proc.memory_info().rss)
    med = statistics.median(rss_samples)
    assert rss_samples[-1] <= med * 1.04, f"RSS drift: median={med} last={rss_samples[-1]}"


def test_high_volume_reinitialization_randomized_parameters():
    """Rapid re-initialization of one engine (set_config + set_shot on every call): no crash."""
    rnd = random.Random(1337)
    eng = CythonizedRK4IntegrationEngine({})
    for i in range(1000):
        table = TableG1 if (i % 3 == 0) else TableG7
        dm = DragModel(0.25 + rnd.random() * 0.05, table)
        shot = _shot(dm, 2500 + rnd.random() * 400)
        assert len(_short(eng, shot)) > 1
        if (i + 1) % 400 == 0:
            gc.collect()


def test_engine_object_loop_25000():
    """25000 engine constructions and deletions: RSS stays flat after warm-up."""
    psutil = pytest.importorskip("psutil", reason="psutil has no wheel on every platform")

    proc = psutil.Process()
    for _ in range(1000):
        CythonizedRK4IntegrationEngine({})
    gc.collect()
    before = proc.memory_info().rss
    for _ in range(CALLS):
        CythonizedRK4IntegrationEngine({})
    gc.collect()
    after = proc.memory_info().rss
    # Allow a small allocator slack (4 MiB); a leaked engine (tens of KiB with its buffers) would show up far above it
    assert after - before < 4 * 1024 * 1024, f"RSS grew by {after - before} bytes over {CALLS} engines"


def test_traj_seq_loop_25000():
    """25000 sequences: create, append a few rows, read them, drop. No Python-visible retention and flat RSS."""
    psutil = pytest.importorskip("psutil", reason="psutil has no wheel on every platform")

    _freeze_gc()
    proc = psutil.Process()

    def once():
        seq = CythonizedBaseTrajSeq()
        for k in range(8):
            seq.append(0.1 * k, 10.0 * k, 0.5 * k, 0.0, 2000.0 - k, 1.0, 0.0, 2.0)
        assert len(seq) == 8
        _ = seq[3]
        _ = seq.get_at("time", 0.25)
        return seq

    for _ in range(1000):
        once()
    gc.collect()
    rss0 = proc.memory_info().rss
    tracemalloc.start()
    snap0 = tracemalloc.take_snapshot()
    for _ in range(CALLS):
        once()
    gc.collect()
    snap1 = tracemalloc.take_snapshot()
    tracemalloc.stop()
    diff = sum(s.size_diff for s in snap1.compare_to(snap0, "filename"))
    assert diff < 10_000, f"{diff} bytes retained by Python"
    assert proc.memory_info().rss - rss0 < 4 * 1024 * 1024


def test_error_path_loop_25000():
    """Error returns (a failing C call) do not leak the exception payload objects."""
    psutil = pytest.importorskip("psutil", reason="psutil has no wheel on every platform")

    from py_ballisticcalc.exceptions import OutOfRangeError

    proc = psutil.Process()
    eng = CythonizedRK4IntegrationEngine({})
    shot = _shot()
    seq = CythonizedBaseTrajSeq()
    for _ in range(2000):
        with pytest.raises(IndexError):
            seq[5]
    gc.collect()
    rss0 = proc.memory_info().rss
    for _ in range(CALLS):
        try:
            seq[5]
        except IndexError:
            pass
    # an out-of-range ask through the engine builds an OutOfRangeError each time
    for _ in range(2000):
        try:
            eng.find_max_range(shot, (-90.0, -89.99))
        except OutOfRangeError:
            pass
        except Exception:
            pass
    gc.collect()
    assert proc.memory_info().rss - rss0 < 4 * 1024 * 1024
