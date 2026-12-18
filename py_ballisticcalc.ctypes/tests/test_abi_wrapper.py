"""Wrapper-level behaviour of the ctypes binding of the C ABI v3 (bclibc_ffi.h): the load-time checks, the status table, the
index and row handling, the per-engine lock, the engine lifetime and the integration step.

Mirrors ``py_ballisticcalc.exts/tests/test_abi_wrapper.py`` (same section names, same vectors where the behaviour is the
same). The rules that need no library are in ``test_loader.py``; these use the library (the ``G`` fixture skips them where it
is not built).
"""

from __future__ import annotations

import ctypes
import gc
import math
import sys
import threading

import pytest
from _lazy import lazy

from py_ballisticcalc.drag_model import DragModel
from py_ballisticcalc.drag_tables import TableG7
from py_ballisticcalc.exceptions import InterceptionError, OutOfRangeError, SolverRuntimeError, ZeroFindingError
from py_ballisticcalc.munition import Ammo, Weapon
from py_ballisticcalc.shot import Shot
from py_ballisticcalc.trajectory_data import BaseTrajData, TrajectoryData
from py_ballisticcalc.unit import Angular, Distance, Velocity

native = lazy("py_ballisticcalc_ctypes._native")
_loader = lazy("py_ballisticcalc_ctypes._loader")

ENGINE_NAMES = (
    "NativeEulerIntegrationEngine",
    "NativeRK4IntegrationEngine",
    "NativeVelocityVerletIntegrationEngine",
    "NativeCashKarpIntegrationEngine",
    "NativeDormandPrinceIntegrationEngine",
    "NativeTsitourasIntegrationEngine",
)


def _shot(**kw) -> Shot:
    return Shot(ammo=Ammo(dm=DragModel(0.31, TableG7), mv=Velocity.FPS(2700)), weapon=Weapon(**kw))


def _engine(name="NativeRK4IntegrationEngine", config=None):
    return getattr(native, name)({} if config is None else config)


def _fingerprint(rows):
    return tuple(
        (r.time, r.distance.raw_value, r.height.raw_value, r.velocity.raw_value, r.windage.raw_value) for r in rows
    )


# ---- version and layout checks of the loaded library ---------------------------------------------------------------------


def test_the_library_of_this_build_passes_the_checks(G):
    native._check_library(G)  # does not raise
    assert G.BCLIBCFFI_LAYOUT_FIELD_COUNT == 97


def test_header_macros_are_the_wrappers_abi_version(G):
    assert (G.BCLIBCFFI_ABI_VERSION_MAJOR, G.BCLIBCFFI_ABI_VERSION_MINOR) == (3, 0)


def _real_layout(G):
    count = G.BCLIBCFFI_get_layout(None, 0)
    buf = (ctypes.c_int32 * count)()
    assert G.BCLIBCFFI_get_layout(buf, count) == count
    return count, buf


def test_the_layout_table_of_the_library_equals_the_ctypes_structures(G):
    _, buf = _real_layout(G)
    structs = [getattr(G, f"BCLIBCFFI_{name}") for name in _loader.LAYOUT_STRUCTS]
    ours = _loader.layout_values(structs)
    assert len(ours) == G.BCLIBCFFI_LAYOUT_FIELD_COUNT == 97
    assert list(buf)[:97] == ours


def _patched_layout(G, monkeypatch, *, change=None, count=None):
    """get_layout of the library with one value changed (index -> new value), or another length reported."""
    real = G.BCLIBCFFI_get_layout

    def fake(out, out_len):
        n = real(out, out_len)
        if out is not None:
            for index, value in (change or {}).items():
                if index < out_len:
                    out[index] = value
        return n if count is None else count

    monkeypatch.setattr(G, "BCLIBCFFI_get_layout", fake)


@pytest.mark.parametrize(
    "index", [0, 1, 8, 9, 53, 96]
)  # the first and the last values; sizeof and offsets of different structs
def test_layout_mismatch_in_any_of_the_97_values_raises(G, monkeypatch, index):
    _, buf = _real_layout(G)
    _patched_layout(G, monkeypatch, change={index: buf[index] + 4})
    with pytest.raises(ImportError, match="layout"):
        native._check_library(G)


def test_layout_value_beyond_the_97_is_not_compared(G, monkeypatch):
    """A newer minor appends structs to the table: the wrapper ignores what it does not know."""
    count, _ = _real_layout(G)
    real = G.BCLIBCFFI_get_layout

    def longer(out, out_len):
        real(out, min(out_len, count))
        if out is not None:
            for k in range(count, min(out_len, count + 6)):
                out[k] = 1234 + k
        return count + 6

    monkeypatch.setattr(G, "BCLIBCFFI_get_layout", longer)
    native._check_library(G)


def test_layout_shorter_than_97_is_an_older_library(G, monkeypatch):
    _patched_layout(G, monkeypatch, count=96)
    with pytest.raises(ImportError, match="older"):
        native._check_library(G)


def test_a_wrong_ctypes_structure_is_found_by_the_check(G, monkeypatch):
    """The deliberately wrong struct: a Shot whose calc_step is a float moves every later member."""
    fields = [(n, ctypes.c_float if n == "calc_step" else t) for n, t in G.BCLIBCFFI_Shot._fields_]

    class BadShot(ctypes.Structure):
        _fields_ = fields

    BadShot.__name__ = "BCLIBCFFI_Shot"
    monkeypatch.setattr(G, "BCLIBCFFI_Shot", BadShot)
    with pytest.raises(ImportError, match="Shot"):
        native._check_library(G)


@pytest.mark.parametrize("name", ["Error", "Config", "TrajectoryData", "StepStats"])
def test_every_structure_is_checked_not_only_the_first(G, monkeypatch, name):
    original = getattr(G, f"BCLIBCFFI_{name}")
    fields = list(original._fields_)
    fields.append(("extra", ctypes.c_double))  # a member the header does not have: size differs

    bad = type(f"BCLIBCFFI_{name}", (ctypes.Structure,), {"_fields_": fields})
    monkeypatch.setattr(G, f"BCLIBCFFI_{name}", bad)
    with pytest.raises(ImportError, match=name):
        native._check_library(G)


def test_check_library_refuses_a_library_of_another_abi_major(G, monkeypatch):
    monkeypatch.setattr(G, "BCLIBCFFI_get_version", lambda: b"4.0.0")
    with pytest.raises(ImportError, match=r"4\.0\.0"):
        native._check_library(G)


def test_check_library_turns_a_library_without_get_layout_into_import_error(G, monkeypatch):
    """A library older than ABI v3 has no get_layout: an ImportError that says so, not an AttributeError."""
    monkeypatch.delattr(G, "BCLIBCFFI_get_layout")
    with pytest.raises(ImportError, match="get_layout"):
        native._check_library(G)


def test_check_library_skips_a_describe_build_before_the_tag(G, monkeypatch):
    monkeypatch.setattr(G, "BCLIBCFFI_get_version", lambda: b"2.2.1-124-g1a5b6a1")
    native._check_library(G)


def test_a_refused_library_leaves_the_loader_unloaded(G, monkeypatch):
    """The checks run before the library is published: a refused one is not half loaded, and the next call tries again."""
    module = native._module()  # monkeypatch needs the module itself (the lazy proxy is not one)
    monkeypatch.setattr(module, "_LIB", None)
    monkeypatch.setattr(module, "_G", None)
    monkeypatch.setattr(G, "BCLIBCFFI_get_version", lambda: b"4.0.0")
    with pytest.raises(ImportError):
        native._load_library()
    assert module._LIB is None
    with pytest.raises(ImportError):  # not cached as a success, not a different error the second time
        native._load_library()
    monkeypatch.undo()
    native._load_library()  # the genuine library loads after the refusal
    assert module._LIB is not None


# ---- error kinds of the status table ------------------------------------------------------------------------------------


def _error(G, code: int, message: str = "boom", f=(0.0, 0.0, 0.0), i0: int = 0):
    err = G.BCLIBCFFI_Error()
    err.code = code
    err.message = message.encode()
    err.f64_0, err.f64_1, err.f64_2 = f
    err.i32_0 = i0
    return err


def _raised(call, *args):
    with pytest.raises(BaseException) as info:
        call(*args)
    return info.value


def test_status_codes_are_the_headers(G):
    assert [
        G.BCLIBCFFI_OK,
        G.BCLIBCFFI_ERR_SOLVER_RUNTIME,
        G.BCLIBCFFI_ERR_OUT_OF_RANGE,
        G.BCLIBCFFI_ERR_ZERO_FINDING,
        G.BCLIBCFFI_ERR_INTERCEPTION,
        G.BCLIBCFFI_ERR_DOMAIN,
        G.BCLIBCFFI_ERR_INVALID_ARGUMENT,
        G.BCLIBCFFI_ERR_OUT_OF_BOUNDS,
        G.BCLIBCFFI_ERR_LOGIC,
        G.BCLIBCFFI_ERR_RUNTIME,
    ] == [0, 1, 2, 3, 4, 6, 7, 8, 9, 10]


def test_generic_status_is_gone(G):
    """ABI v3 has no GENERIC (5 is reserved and never returned): neither the bindings nor the wrapper name it."""
    assert not hasattr(G, "BCLIBCFFI_ERR_GENERIC")


@pytest.mark.parametrize(
    "code, exc",
    [
        (6, ValueError),  # DOMAIN
        (7, ValueError),  # INVALID_ARGUMENT
        (8, IndexError),  # OUT_OF_BOUNDS
        (9, RuntimeError),  # LOGIC
        (10, RuntimeError),  # RUNTIME
    ],
)
def test_non_solver_kinds_map_to_their_builtin_exception(G, code, exc):
    for raiser in (native.raise_engine_error, native.raise_std_error):
        error = _raised(raiser, _error(G, code))
        assert type(error) is exc  # exactly: SolverRuntimeError is a RuntimeError too, and must not be what LOGIC gives
        assert str(error) == "boom"


@pytest.mark.parametrize("code", [5, 11, 12, 99, -1, 2**31 - 1])
def test_reserved_and_unknown_statuses_are_runtime_error_never_success(G, code):
    """The reserved 5 and any status a newer minor adds: the most general kind (a plain RuntimeError), never silent."""
    for raiser in (native.raise_engine_error, native.raise_std_error):
        error = _raised(raiser, _error(G, code, "what?"))
        assert type(error) is RuntimeError
        assert str(error) == "what?"


def test_solver_runtime_status(G):
    error = _raised(native.raise_engine_error, _error(G, 1, "Non-finite integration state"))
    assert type(error) is SolverRuntimeError
    assert str(error) == "Non-finite integration state"


def test_out_of_range_status_carries_its_payload(G):
    error = _raised(native.raise_engine_error, _error(G, 2, "Out of range", f=(900.0, 450.0, 0.25)))
    assert type(error) is OutOfRangeError
    assert error.requested_distance.raw_value == Distance.Foot(900.0).raw_value
    assert error.max_range is not None and error.max_range._feet == pytest.approx(450.0)
    assert error.look_angle is not None and error.look_angle._rad == pytest.approx(0.25)
    assert str(error).endswith(". Out of range")


def test_zero_finding_status_carries_its_payload(G):
    error = _raised(native.raise_engine_error, _error(G, 3, "Error non-convergent", f=(0.5, 0.125, 0.0), i0=7))
    assert type(error) is ZeroFindingError
    assert error.zero_finding_error == 0.5
    assert error.iterations_count == 7
    assert error.last_barrel_elevation._rad == pytest.approx(0.125)
    assert error.reason == "Error non-convergent"


def test_interception_status_carries_the_last_valid_point(G):
    err = _error(G, 4, "Interception failed")
    err.raw_data.time = 0.75
    err.raw_data.px = 111.0
    err.raw_data.vx = 2000.0
    err.raw_data.mach = 1116.0
    err.full_data.time = 0.75
    err.full_data.distance_ft = 111.0
    error = _raised(native.raise_engine_error, err)
    assert type(error) is InterceptionError
    raw, full = error.last_data
    assert isinstance(raw, BaseTrajData) and isinstance(full, TrajectoryData)
    assert raw.time == 0.75 and raw.position.x == 111.0 and raw.velocity.x == 2000.0 and raw.mach == 1116.0
    assert full.distance._feet == pytest.approx(111.0)


def test_solver_kinds_outside_engine_operations_are_runtime_error(G):
    """The sequence/interpolation/set-up path (raise_std_error) has no solver payloads: as result.pxd, they are RuntimeError."""
    for code in (1, 2, 3, 4):
        error = _raised(native.raise_std_error, _error(G, code, "x"))
        assert type(error) is RuntimeError


# the vectors of the header ("Error messages are verbatim")
STRIP_VECTORS = [
    ("Value error (X).", "X."),
    ("Runtime error (X)", "X"),
    ("Value error (X). Out of range", "X. Out of range"),
    ("Value error (a) b (c)", "a) b (c"),  # the LAST ')' closes
    ("Value error (a (b) c", "a (b c"),  # a message cut at 511 bytes lost its ')': the rule is applied as it is
    ("Value error ()", "Value error ()"),  # the only ')' is right after the prefix: not strictly after
    ("Value error ().", "Value error ()."),
    ("Runtime error ()x", "Runtime error ()x"),
    ("Value error (no close", "Value error (no close"),
    ("Value error(X)", "Value error(X)"),  # not the prefix
    ("value error (X)", "value error (X)"),  # case matters
    ("Index out of bounds", "Index out of bounds"),
    ("", ""),
    ("Logic error (X)", "Logic error (X)"),  # only the two prefixes of the header
    ("prefix Value error (X)", "prefix Value error (X)"),  # only at the start
]


@pytest.mark.parametrize("message, expected", STRIP_VECTORS)
def test_strip_core_decoration_vectors(message, expected):
    assert native.strip_core_decoration(message) == expected


def test_engine_operations_strip_the_prefix_of_every_kind(G):
    message = "Value error (gravity_constant must be negative)."
    cases = {
        1: SolverRuntimeError,
        6: ValueError,
        7: ValueError,
        8: IndexError,
        9: RuntimeError,
        10: RuntimeError,
        99: RuntimeError,
    }
    for code, exc in cases.items():
        error = _raised(native.raise_engine_error, _error(G, code, message))
        assert isinstance(error, exc)
        assert str(error) == "gravity_constant must be negative."
    assert str(_raised(native.raise_engine_error, _error(G, 4, "Runtime error (X)"))) == "X"
    assert _raised(native.raise_engine_error, _error(G, 3, "Runtime error (X)")).reason == "X"
    assert str(_raised(native.raise_engine_error, _error(G, 2, "Runtime error (X)"))).endswith(". X")


@pytest.mark.parametrize("code", [1, 6, 7, 8, 9, 10, 99])
def test_other_operations_keep_the_message_verbatim(G, code):
    message = "Value error (kept as the core wrote it)."
    error = _raised(native.raise_std_error, _error(G, code, message))
    assert str(error) == message


def test_the_core_prefix_of_an_engine_operation_is_stripped_end_to_end(G):
    """The core's text carries "Value error (" and the ABI returns it verbatim ("Value error (Barrel elevation must be greater
    than 0 to find apex)."): the engine strips it. (The python config refuses a bad gravity itself, so the gravity text of the
    header cannot be reached through an engine; this is the other prefixed message of the header.)"""
    eng = _engine()
    with pytest.raises(ValueError) as info:
        eng.find_apex(_shot())  # barrel elevation 0
    assert str(info.value) == "Barrel elevation must be greater than 0 to find apex."


def test_sequence_call_messages_are_verbatim(G):
    """traj_seq_* messages pass through unchanged (the core's text, no prefix handling)."""
    seq = native.NativeBaseTrajSeq()
    direct = G.BCLIBCFFI_Error()
    handle = ctypes.POINTER(G.BCLIBCFFI_TrajSeq)()
    assert G.BCLIBCFFI_traj_seq_create(ctypes.byref(handle), ctypes.byref(direct)) == 0
    out = G.BCLIBCFFI_BaseTrajData()
    assert G.BCLIBCFFI_traj_seq_get(handle, 0, ctypes.byref(out), ctypes.byref(direct)) == G.BCLIBCFFI_ERR_OUT_OF_BOUNDS
    expected = direct.message.decode()
    G.BCLIBCFFI_traj_seq_destroy(handle)
    with pytest.raises(IndexError) as info:
        seq[0]
    assert str(info.value) == expected != ""


# ---- TrajSeq indices -----------------------------------------------------------------------------------------------------

INT32_MAX = 2**31 - 1


@pytest.mark.parametrize(
    "index, expected",
    [
        (0, 0),
        (7, 7),
        (-7, -7),
        (INT32_MAX, INT32_MAX),
        (-INT32_MAX, -INT32_MAX),
        (INT32_MAX + 1, INT32_MAX),
        (-(INT32_MAX + 1), -INT32_MAX),  # INT32_MIN would be a value of its own for the library: clamp to -INT32_MAX
        (2**32, INT32_MAX),  # 2**32 is 0 modulo 2**32: a wrap-around would read step 0
        (2**32 + 1, INT32_MAX),
        (2**63 - 1, INT32_MAX),
        (2**70, INT32_MAX),
        (-(2**40), -INT32_MAX),
        (-(2**70), -INT32_MAX),
    ],
)
def test_index_clamp_to_int32(index, expected):
    assert native._clamp_index(index) == expected


def _seq_of(n: int):
    seq = native.NativeBaseTrajSeq()
    for k in range(n):
        seq.append(0.1 * k, 10.0 * k, 0.0, 0.0, 100.0, 0.0, 0.0, 1.0)
    return seq


def test_seq_huge_index_is_index_error(G):
    seq = native.NativeBaseTrajSeq()
    seq.append(0.0, 0.0, 0.0, 0.0, 1.0, 0.0, 0.0, 1.0)
    for idx in (2**31, 2**32, 2**32 + 1, 2**40, -(2**40), 2**63 - 1, 2**70, -(2**70)):
        with pytest.raises(IndexError):
            seq[idx]
    assert seq[-1] is not None
    assert seq[0] is not None


def test_seq_interpolate_at_index_edges(G):
    seq = _seq_of(4)
    # the library normalises a negative index once: -3 is the same step as 1
    a = seq.interpolate_at(1, "time", 0.15)
    b = seq.interpolate_at(-3, "time", 0.15)
    assert a.time == b.time and a.position.x == b.position.x
    for idx in (0, 3, 2**32 + 1, 2**40, -(2**40), 2**70):
        with pytest.raises(IndexError):
            seq.interpolate_at(idx, "time", 0.15)


# ---- the borrowed rows of integrate are copied ----------------------------------------------------------------------------


def test_copy_records_is_independent_of_the_source(G):
    """`engine_integrate` rows are valid until the next integrate on that engine: the wrapper copies them first."""
    size = ctypes.sizeof(G.BCLIBCFFI_TrajectoryData)
    rows = (G.BCLIBCFFI_TrajectoryData * 3)()
    for k, row in enumerate(rows):
        row.time = 0.5 * (k + 1)
        row.distance_ft = 100.0 * (k + 1)
    pointer = ctypes.cast(rows, ctypes.POINTER(G.BCLIBCFFI_TrajectoryData))
    snapshot = ctypes.string_at(rows, 3 * size)
    copy = native._copy_records(pointer, 3)
    assert type(copy) is bytes and len(copy) == 3 * size
    assert copy == snapshot
    for row in rows:  # the engine's next integrate overwrites (or frees) the rows
        row.time = -1.0
        row.distance_ft = -1.0
    assert copy == snapshot


def test_copy_records_of_nothing_is_empty(G):
    assert native._copy_records(None, 0) == b""
    assert native._copy_records(ctypes.POINTER(G.BCLIBCFFI_TrajectoryData)(), 0) == b""


@pytest.mark.parametrize("name", ENGINE_NAMES)
def test_integrate_twice_keeps_the_first_result(name):
    """The second integrate of an engine overwrites the rows of the first inside the library; the first result is its own."""
    eng = _engine(name)
    first_shot = _shot()
    other = _shot(twist=Distance.Inch(8))
    other.relative_angle = Angular.Degree(4)
    first = eng.integrate(first_shot, Distance.Yard(500), Distance.Yard(50))
    snapshot = _fingerprint(first)
    assert len(snapshot) >= 5
    second = eng.integrate(other, Distance.Yard(900), Distance.Yard(25))
    assert _fingerprint(second) != snapshot
    assert _fingerprint(first) == snapshot  # still what it was
    again = _engine(name).integrate(first_shot, Distance.Yard(500), Distance.Yard(50))
    assert _fingerprint(again) == snapshot  # and what a fresh engine gives


def test_dense_trajectory_outlives_the_next_integrate():
    eng = _engine()
    first = eng.integrate(_shot(), Distance.Yard(300), Distance.Yard(50), dense_output=True)
    dense = first.base_data
    n = len(dense)
    times = [dense[i].time for i in range(n)]
    eng.integrate(_shot(twist=Distance.Inch(8)), Distance.Yard(900), Distance.Yard(25), dense_output=True)
    assert len(dense) == n
    assert [dense[i].time for i in range(n)] == times


# ---- one engine shared by threads --------------------------------------------------------------------------------------------


@pytest.mark.skipif(sys.platform == "emscripten", reason="no threads in Pyodide")
@pytest.mark.parametrize("name", ["NativeRK4IntegrationEngine", "NativeDormandPrinceIntegrationEngine"])
def test_two_threads_one_engine_never_overlap_native_calls(G, spy, name):
    """Every operation of one engine object is serialised by its lock: no two native calls on one handle run at once."""
    for fn in (
        "BCLIBCFFI_engine_set_config",
        "BCLIBCFFI_engine_set_shot",
        "BCLIBCFFI_engine_set_method",
        "BCLIBCFFI_engine_integrate",
        "BCLIBCFFI_engine_zero_angle",
        "BCLIBCFFI_engine_find_apex",
        "BCLIBCFFI_engine_get_step_stats",
    ):
        spy.wrap(
            fn, delay=0.001
        )  # a pause inside the native call, so that an unguarded second thread is inside at the same time
    eng = _engine(name)
    shots = [_shot(), _shot(twist=Distance.Inch(8))]
    for shot in shots:
        shot.relative_angle = Angular.Degree(2)  # find_apex needs a barrel elevation above 0
    errors: list = []
    barrier = threading.Barrier(2)

    def run(i):
        try:
            barrier.wait(10)
            for _ in range(25):
                eng.integrate(shots[i], Distance.Yard(200), Distance.Yard(50))
                eng.zero_angle(shots[i], Distance.Yard(100))
                eng.find_apex(shots[i])
        except BaseException as exc:  # noqa: BLE001
            errors.append(repr(exc))

    threads = [threading.Thread(target=run, args=(i,)) for i in (0, 1)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(120)
    assert not any(t.is_alive() for t in threads), "deadlock"
    assert not errors, errors
    assert spy.calls["BCLIBCFFI_engine_integrate"] >= 50
    assert spy.max_per_handle == 1


@pytest.mark.skipif(sys.platform == "emscripten", reason="no threads in Pyodide")
def test_two_threads_two_engines_do_run_in_parallel(G, spy):
    """The lock is per engine, not global: this is also what shows that the test above can see an overlap."""
    gate = threading.Barrier(2, timeout=10)
    broken: list[bool] = []

    def meet(_handle):
        try:
            gate.wait()
        except threading.BrokenBarrierError:
            broken.append(True)

    spy.wrap("BCLIBCFFI_engine_integrate", before=meet)
    engines = [_engine(), _engine()]
    errors: list = []

    def run(eng):
        try:
            eng.integrate(_shot(), Distance.Yard(100), Distance.Yard(50))
        except BaseException as exc:  # noqa: BLE001
            errors.append(repr(exc))

    threads = [threading.Thread(target=run, args=(e,)) for e in engines]
    for t in threads:
        t.start()
    for t in threads:
        t.join(60)
    assert not errors, errors
    assert not broken, "the second engine waited for the first: the lock is global"
    assert spy.max_total == 2


def test_the_engine_lock_is_not_reentrant_and_is_released_after_an_error(G):
    eng = _engine()
    assert eng._lock.acquire(blocking=False)
    try:
        assert not eng._lock.acquire(blocking=False)  # a plain lock: the same thread cannot take it twice
    finally:
        eng._lock.release()
    broken = _engine()
    with pytest.raises(ValueError):
        broken.find_apex(_shot())  # a status of the library, raised after the native call
    assert broken._lock.acquire(blocking=False), "the lock of an operation that failed was not released"
    broken._lock.release()


# ---- engine lifetime -------------------------------------------------------------------------------------------------------


@pytest.mark.skipif(sys.implementation.name == "graalpy", reason="GraalPy does not finalise on gc.collect() deterministically")
def test_engine_handle_is_destroyed_once_on_collection(G, spy):
    spy.count_lifecycle()
    eng = _engine()
    eng.integrate(_shot(), Distance.Yard(100), Distance.Yard(50))
    assert spy.created == 1 and spy.destroyed == []
    finalizer = eng._finalizer
    assert finalizer.alive
    ours = ctypes.cast(finalizer.peek()[2][0], ctypes.c_void_p).value  # the handle of this engine
    del eng
    gc.collect()
    assert not finalizer.alive
    # other engines of earlier tests may be finalised in the same collection (GraalPy collects lazily): only ours counts
    assert spy.destroyed.count(ours) == 1
    gc.collect()
    assert spy.destroyed.count(ours) == 1  # never twice


def test_close_destroys_once_and_is_idempotent(G, spy):
    spy.count_lifecycle()
    eng = _engine()
    eng.close()
    assert len(spy.destroyed) == 1
    eng.close()
    eng.close()
    assert len(spy.destroyed) == 1
    assert not eng._finalizer.alive
    del eng
    gc.collect()
    assert len(spy.destroyed) == 1  # the finalizer does not destroy a handle that close() already did


def test_operations_after_close_are_an_error_not_a_use_after_free(G, spy):
    spy.count_lifecycle()
    eng = _engine()
    eng.close()
    with pytest.raises(RuntimeError, match="closed"):
        eng.integrate(_shot(), Distance.Yard(100), Distance.Yard(50))
    with pytest.raises(RuntimeError, match="closed"):
        eng.zero_angle(_shot(), Distance.Yard(100))
    assert "BCLIBCFFI_engine_integrate" not in spy.calls  # nothing reached the library with a destroyed handle


def test_step_stats_after_close_is_an_error(G):
    eng = _engine("NativeCashKarpIntegrationEngine")
    eng.integrate(_shot(), Distance.Yard(100), Distance.Yard(50))
    assert eng.get_step_stats()[0] > 0
    eng.close()
    with pytest.raises(RuntimeError, match="closed"):
        eng.get_step_stats()


@pytest.mark.parametrize("flags", [2**31, 2**40, -(2**31) - 1])
def test_filter_flags_outside_int32_raise_overflow_error_like_exts(G, spy, flags):
    """exts types the argument `int`: a value that does not fit is an OverflowError, not a wrapped flag."""
    spy.wrap("BCLIBCFFI_engine_integrate")
    eng = _engine()
    with pytest.raises(OverflowError):
        eng.integrate(_shot(), Distance.Yard(100), Distance.Yard(50), filter_flags=flags)
    assert "BCLIBCFFI_engine_integrate" not in spy.calls


def test_filter_flags_of_the_int32_range_are_accepted(G):
    eng = _engine()
    eng.integrate(_shot(), Distance.Yard(100), Distance.Yard(50), filter_flags=2**31 - 1)


@pytest.mark.skipif(sys.implementation.name == "graalpy", reason="GraalPy does not finalise on gc.collect() deterministically")
def test_the_finalizer_does_not_keep_the_engine_alive(G, spy):
    import weakref

    spy.count_lifecycle()
    eng = _engine()
    ref = weakref.ref(eng)
    del eng
    gc.collect()
    assert ref() is None
    assert len(spy.destroyed) == 1


def test_a_failed_engine_create_raises_and_leaves_nothing_to_destroy(G, spy, monkeypatch):
    """engine_create reports a failure (out of memory, RUNTIME): the wrapper raises, and no handle is destroyed later."""
    spy.count_lifecycle()
    monkeypatch.setattr(G, "BCLIBCFFI_engine_create", lambda out, err: G.BCLIBCFFI_ERR_RUNTIME)
    with pytest.raises(RuntimeError):
        _engine()
    gc.collect()
    assert spy.destroyed == []


# ---- the integration step is not silently replaced -------------------------------------------------------------------------


@pytest.mark.parametrize("name", ENGINE_NAMES)
@pytest.mark.parametrize("value", [0.0, -1.0, -1e-9])
def test_non_positive_default_time_step_is_rejected_before_set_shot(G, spy, name, value):
    """The ABI resolves a calc_step <= 0 (or NaN) to the method default; the wrapper must not let that hide a bad setting."""
    spy.wrap("BCLIBCFFI_engine_set_shot")
    eng = _engine(name)
    eng.DEFAULT_TIME_STEP = value
    for call in (
        lambda: eng.integrate(_shot(), Distance.Yard(100), Distance.Yard(50)),
        lambda: eng.zero_angle(_shot(), Distance.Yard(100)),
        lambda: eng.find_max_range(_shot()),
    ):
        with pytest.raises(ValueError, match="DEFAULT_TIME_STEP"):
            call()
    assert "BCLIBCFFI_engine_set_shot" not in spy.calls
    assert eng._lock.acquire(blocking=False), "the lock was kept by the rejected call"
    eng._lock.release()
    del eng.DEFAULT_TIME_STEP  # back to the class default: the engine is usable again
    assert len(eng.integrate(_shot(), Distance.Yard(100), Distance.Yard(50))) >= 2
    assert spy.calls["BCLIBCFFI_engine_set_shot"] >= 1


@pytest.mark.parametrize("name", ENGINE_NAMES)
def test_nan_default_time_step_is_a_solver_error_as_before(G, spy, name):
    spy.wrap("BCLIBCFFI_engine_set_shot")
    eng = _engine(name)
    eng.DEFAULT_TIME_STEP = float("nan")
    with pytest.raises(SolverRuntimeError, match="Non-finite integration state"):
        eng.integrate(_shot(), Distance.Yard(100), Distance.Yard(50))
    assert "BCLIBCFFI_engine_set_shot" not in spy.calls


def test_a_valid_step_reaches_the_library_as_given(G, monkeypatch):
    """calc_step = DEFAULT_TIME_STEP * cStepMultiplier is what set_shot receives (no default substituted by the wrapper)."""
    seen: list[float] = []
    real = G.BCLIBCFFI_engine_set_shot

    def record(eng, shot, err):
        seen.append(shot.contents.calc_step if hasattr(shot, "contents") else shot._obj.calc_step)
        return real(eng, shot, err)

    monkeypatch.setattr(G, "BCLIBCFFI_engine_set_shot", record)
    eng = _engine(config={"cStepMultiplier": 2.0})
    eng.DEFAULT_TIME_STEP = 0.004
    eng.integrate(_shot(), Distance.Yard(100), Distance.Yard(50))
    assert seen and seen[-1] == pytest.approx(0.008)
    assert math.isfinite(seen[-1]) and seen[-1] > 0
