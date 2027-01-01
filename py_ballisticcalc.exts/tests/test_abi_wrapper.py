"""Wrapper-level behaviour of the C ABI binding: version check, error kinds, termination reasons, index handling."""

from __future__ import annotations

import sys

import pytest

from py_ballisticcalc.drag_model import DragDataPoint, DragModel
from py_ballisticcalc.drag_tables import TableG7
from py_ballisticcalc.exceptions import InterceptionError, OutOfRangeError, RangeError, ZeroFindingError
from py_ballisticcalc.munition import Ammo, Weapon
from py_ballisticcalc.shot import Shot
from py_ballisticcalc.trajectory_data import TrajectoryData
from py_ballisticcalc.unit import Angular, Distance, Velocity
from py_ballisticcalc_exts import CythonizedRK4IntegrationEngine
from py_ballisticcalc_exts._test_helpers import abi_version_check, make_base_traj_data, range_error_for_reason
from py_ballisticcalc_exts.traj_data import CythonizedBaseTrajData, CythonizedBaseTrajSeq


def _shot(**kw) -> Shot:
    return Shot(ammo=Ammo(dm=DragModel(0.31, TableG7), mv=Velocity.FPS(2700)), weapon=Weapon(**kw))


# ---- version check -------------------------------------------------------------------------------------------------


@pytest.mark.parametrize("version", ["3.0.0", "3.0.7", "3.9.0", "3.0.0-rc1", "dev", "", "unknown", "2.2.1-74-g6a17dfc", "1.0.0-3-gabc"])
def test_version_check_accepts(version):
    abi_version_check(version)


@pytest.mark.parametrize("version", ["4.0.0", "2.2.1", "9.0.0-1-gabc", "2.9.9"])
def test_version_check_rejects_other_major(version):
    with pytest.raises(ImportError):
        abi_version_check(version)


def test_version_check_accepts_newer_minor():
    # the header of this build is 3.0.x: a 3.<minor lower than the header's> is not constructible while minor == 0,
    # so pin the boundary that exists: the same major is accepted with any larger minor
    abi_version_check("3.1.0")


# ---- termination reasons -------------------------------------------------------------------------------------------


def test_termination_reason_target_range_is_normal_end():
    assert range_error_for_reason(1) is None


@pytest.mark.parametrize(
    "reason,kind",
    [(2, RangeError.MinimumVelocityReached), (3, RangeError.MaximumDropReached), (4, RangeError.MinimumAltitudeReached)],
)
def test_termination_reason_short_ends(reason, kind):
    err = range_error_for_reason(reason)
    assert isinstance(err, RangeError)
    assert err.reason == kind


@pytest.mark.parametrize("reason", [0, 5, 6, -1, 99])
def test_termination_reason_not_returned_by_ok_is_runtime_error(reason):
    with pytest.raises(RuntimeError, match="termination reason"):
        range_error_for_reason(reason)


# ---- error kinds of the status table -------------------------------------------------------------------------------


def test_out_of_range_error_payload():
    eng = CythonizedRK4IntegrationEngine({})
    with pytest.raises(OutOfRangeError) as ei:
        eng.zero_angle(_shot(), Distance.Mile(300))
    assert ei.value.requested_distance is not None
    assert ei.value.max_range is not None
    assert ei.value.look_angle is not None
    assert "Distance" in str(ei.value) or "range" in str(ei.value).lower()


def test_zero_finding_error_payload():
    eng = CythonizedRK4IntegrationEngine({})
    shot = _shot()
    # A target the barrel cannot reach by a huge look angle: the search does not converge or the range is out
    with pytest.raises((ZeroFindingError, OutOfRangeError)):
        eng.zero_angle(shot, Distance.Yard(100_000))


def test_interception_error_carries_the_last_row_pair():
    eng = CythonizedRK4IntegrationEngine({})
    with pytest.raises(InterceptionError) as ei:
        eng.integrate_raw_at(_shot(), "position.x", 1.0e9)
    last = ei.value.last_data
    assert isinstance(last[0], CythonizedBaseTrajData)
    assert isinstance(last[1], TrajectoryData)
    # the message has no "Runtime error (" decoration of the core
    assert not str(ei.value).startswith(("Runtime error (", "Value error ("))


def test_invalid_key_attribute_is_attribute_error():
    eng = CythonizedRK4IntegrationEngine({})
    with pytest.raises(AttributeError, match="Cannot interpolate on 'bogus'"):
        eng.integrate_raw_at(_shot(), "bogus", 1.0)


def test_domain_status_of_static_interpolate_is_zero_division():
    # three points with equal times: a zero-width segment is a DOMAIN status
    p = make_base_traj_data(1.0, 0.0, 0.0, 0.0, 1.0, 0.0, 0.0, 1.0)
    with pytest.raises(ZeroDivisionError):
        CythonizedBaseTrajData.interpolate("time", 1.0, p, p, p)


# ---- TrajSeq indices -----------------------------------------------------------------------------------------------


def test_seq_huge_index_is_index_error():
    seq = CythonizedBaseTrajSeq()
    seq.append(0.0, 0.0, 0.0, 0.0, 1.0, 0.0, 0.0, 1.0)
    for idx in (2**31, 2**40, -(2**40), 2**63 - 1):
        with pytest.raises(IndexError):
            seq[idx]
    assert seq[-1] is not None
    assert seq[0] is not None


def test_seq_interpolate_at_index_edges():
    seq = CythonizedBaseTrajSeq()
    for k in range(4):
        seq.append(0.1 * k, 10.0 * k, 0.0, 0.0, 100.0, 0.0, 0.0, 1.0)
    # the library normalizes a negative index once: -3 is the same step as 1
    a = seq.interpolate_at(1, "time", 0.15)
    b = seq.interpolate_at(-3, "time", 0.15)
    assert a.time == b.time and a.position.x == b.position.x
    for idx in (0, 3, 2**40, -(2**40)):
        with pytest.raises(IndexError):
            seq.interpolate_at(idx, "time", 0.15)


# ---- one engine, many shots: the per-call set_shot is complete ------------------------------------------------------


def test_engine_state_does_not_leak_between_calls():
    eng = CythonizedRK4IntegrationEngine({})
    hot = _shot()
    twisted = _shot(twist=Distance.Inch(10))
    first = eng.integrate(hot, Distance.Yard(300), Distance.Yard(100))
    eng.integrate(twisted, Distance.Yard(500), Distance.Yard(100))
    again = eng.integrate(hot, Distance.Yard(300), Distance.Yard(100))
    assert [r.distance.raw_value for r in first] == [r.distance.raw_value for r in again]
    assert [r.windage.raw_value for r in first] == [r.windage.raw_value for r in again]
    assert [r.height.raw_value for r in first] == [r.height.raw_value for r in again]


def test_search_ops_do_not_change_the_next_integrate():
    """A search op overwrites the engine's aim; the next call sets the shot again, so the result is the same."""
    eng = CythonizedRK4IntegrationEngine({})
    shot = _shot()
    shot.relative_angle = Angular.Degree(3)
    before = eng.integrate(shot, Distance.Yard(200), Distance.Yard(100))
    eng.zero_angle(shot, Distance.Yard(300))
    eng.find_max_range(shot)
    eng.find_apex(shot)
    after = eng.integrate(shot, Distance.Yard(200), Distance.Yard(100))
    assert [r.height.raw_value for r in before] == [r.height.raw_value for r in after]


def test_two_point_drag_table_integrates():
    dm = DragModel(0.31, [DragDataPoint(0.5, 0.2), DragDataPoint(1.5, 0.18)])
    shot = Shot(ammo=Ammo(dm=dm, mv=Velocity.FPS(2700)), weapon=Weapon())
    eng = CythonizedRK4IntegrationEngine({})
    assert len(eng.integrate(shot, Distance.Yard(100), Distance.Yard(50))) >= 2


# ---- one engine shared by threads --------------------------------------------------------------------------------------


def _fingerprint(rows):
    return tuple((r.time, r.distance.raw_value, r.height.raw_value, r.velocity.raw_value) for r in rows)


@pytest.mark.skipif(sys.platform == "emscripten", reason="no threads in Pyodide")
@pytest.mark.parametrize("engine_cls_name", ["CythonizedRK4IntegrationEngine", "CythonizedDormandPrinceIntegrationEngine"])
def test_two_threads_one_engine_give_single_thread_results(engine_cls_name):
    """The engine descriptor and the wrapper's scratch buffers are guarded by a per-engine lock.

    Two threads call integrate, zero_angle and find_apex on one engine with different shots (different drag tables, so the
    scratch buffers have different sizes, and different winds). Every result equals the single-thread result.
    """
    import threading

    import py_ballisticcalc_exts as exts
    from py_ballisticcalc.drag_tables import TableG1
    from py_ballisticcalc.conditions import Wind
    from py_ballisticcalc.unit import Velocity as V

    eng = getattr(exts, engine_cls_name)({})

    def make(i):
        table = TableG1 if i else TableG7
        shot = Shot(
            ammo=Ammo(dm=DragModel(0.25 + 0.1 * i, table), mv=V.FPS(2500 + 400 * i)),
            weapon=Weapon(twist=Distance.Inch(8 + 4 * i)),
            winds=[Wind(V.MPH(3 + 5 * i), Angular.Degree(90), Distance.Yard(150 * (k + 1))) for k in range(1 + 6 * i)],
        )
        shot.relative_angle = Angular.Degree(2 + i)
        return shot

    shots = [make(0), make(1)]

    def work(i):
        s = shots[i]
        return (
            _fingerprint(eng.integrate(s, Distance.Yard(400 + 200 * i), Distance.Yard(50))),
            eng.zero_angle(s, Distance.Yard(100 + 100 * i)) >> Angular.Radian,
            eng.find_apex(s).time,
        )

    expected = [work(0), work(1)]
    errors: list = []
    barrier = threading.Barrier(2)

    def runner(i):
        try:
            barrier.wait()
            for _ in range(150):
                got = work(i)
                if got != expected[i]:
                    errors.append((i, "result differs from the single-thread result"))
                    return
        except BaseException as e:  # noqa: BLE001
            errors.append((i, repr(e)))

    threads = [threading.Thread(target=runner, args=(i,)) for i in (0, 1)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(120)
    assert not any(t.is_alive() for t in threads), "deadlock"
    assert not errors, errors


# ---- DEFAULT_TIME_STEP is not silently replaced ---------------------------------------------------------------------------


@pytest.mark.parametrize("value", [0.0, -1.0, -1e-9])
def test_non_positive_default_time_step_is_rejected(value):
    """The ABI resolves a calc_step <= 0 to the method default; the wrapper must not let that hide a bad setting."""
    eng = CythonizedRK4IntegrationEngine({})
    eng.DEFAULT_TIME_STEP = value
    for call in (
        lambda: eng.integrate(_shot(), Distance.Yard(100), Distance.Yard(50)),
        lambda: eng.zero_angle(_shot(), Distance.Yard(100)),
        lambda: eng.find_max_range(_shot()),
    ):
        with pytest.raises(ValueError, match="DEFAULT_TIME_STEP"):
            call()
    eng.DEFAULT_TIME_STEP = 0.0025  # the engine is usable again
    assert len(eng.integrate(_shot(), Distance.Yard(100), Distance.Yard(50))) >= 2


def test_nan_default_time_step_is_a_solver_error_as_before():
    from py_ballisticcalc.exceptions import SolverRuntimeError

    eng = CythonizedRK4IntegrationEngine({})
    eng.DEFAULT_TIME_STEP = float("nan")
    with pytest.raises(SolverRuntimeError, match="Non-finite integration state"):
        eng.integrate(_shot(), Distance.Yard(100), Distance.Yard(50))


# ---- layout check of the library (BCLIBCFFI_get_layout against sizeof/offsetof of the compiled-in structs) ---------------

from py_ballisticcalc_exts import base_engine as _base_engine_mod  # noqa: E402
from py_ballisticcalc_exts import bind as _bind  # noqa: E402
from py_ballisticcalc_exts import traj_data as _traj_data_mod  # noqa: E402

_LAYOUT_MODULES = [_base_engine_mod, _traj_data_mod]  # each compiles its own copy of the core


@pytest.mark.parametrize("module", _LAYOUT_MODULES, ids=lambda m: m.__name__.rsplit(".", 1)[-1])
def test_layout_of_the_library_equals_the_compiled_in_structs(module):
    library = module._library_layout()
    expected = _bind._expected_layout()
    assert len(library) >= 97
    assert len(expected) == 97
    assert library[:97] == expected  # every compared entry equal (sizeof and each member offset of the ten structs)


def test_layout_check_accepts_the_real_table():
    _bind._check_layout(_base_engine_mod._library_layout())


def test_layout_value_beyond_the_expected_count_is_not_compared():
    """A newer minor appends structs to the table: the wrapper ignores what it does not know."""
    _bind._check_layout(_base_engine_mod._library_layout()[:97] + [1234, 5678])


@pytest.mark.parametrize("index", [0, 1, 8, 9, 53, 96])  # first and last values, sizeof and offsets of different structs
def test_layout_mismatch_in_any_of_the_97_values_raises(index):
    table = _base_engine_mod._library_layout()
    table[index] += 4
    with pytest.raises(ImportError, match="layout"):
        _bind._check_layout(table)


def test_layout_mismatch_names_the_struct_and_the_member():
    table = _base_engine_mod._library_layout()
    table[9 + 1 + 14 + 1] += 8  # TrajectoryData: index 9 is its sizeof, 10.. its members; 25 = flag
    with pytest.raises(ImportError, match=r"TrajectoryData differs .*offset of flag"):
        _bind._check_layout(table)
    table = _base_engine_mod._library_layout()
    table[9] += 8
    with pytest.raises(ImportError, match=r"TrajectoryData differs .*sizeof"):
        _bind._check_layout(table)


def test_layout_shorter_than_97_is_an_older_library():
    with pytest.raises(ImportError, match="older"):
        _bind._check_layout(_base_engine_mod._library_layout()[:96])
    with pytest.raises(ImportError, match="older"):
        _bind._check_layout([])
