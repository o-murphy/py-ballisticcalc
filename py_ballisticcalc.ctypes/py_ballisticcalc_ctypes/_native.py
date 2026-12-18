# pyright: reportOptionalMemberAccess=false, reportAttributeAccessIssue=false
"""ctypes engines over the bclibc C ABI v3 (include/bclibc/ffi/bclibc_ffi.h).

The engines of py_ballisticcalc.exts with the same public surface, registered as ctypes+rk4, ... (the Cython ones are
cython+rk4, ...); the classes are named Native<Method>IntegrationEngine. The wrapper follows the rules of the header
("Conventions for bindings"): the version and the layout of the library are checked before it is used, every status maps to
an exception as the Cython layer maps it, the rows `engine_integrate` returns are copied before anything else runs, one
engine is used by one thread at a time (a lock per engine), and an engine handle is destroyed exactly once.

The library is loaded lazily on first engine use. Every call of the library goes through ``_G.<name>``, the generated
bindings module, looked up when the call is made.
"""

import ctypes as C
import math
import operator
import os
import struct
import threading
import weakref
from pathlib import Path

from py_ballisticcalc.engines.base_engine import BaseIntegrationEngine as _PyBaseIntegrationEngine
from py_ballisticcalc.engines.base_engine import create_base_engine_config
from py_ballisticcalc.exceptions import (
    InterceptionError,
    OutOfRangeError,
    RangeError,
    SolverRuntimeError,
    ZeroFindingError,
)
from py_ballisticcalc.shot import ShotProps
from py_ballisticcalc.trajectory_data import BaseTrajData, HitResult, TrajectoryData, TrajFlag
from py_ballisticcalc.unit import Angular, Distance, Energy, Unit, Velocity, Weight
from py_ballisticcalc.vector import Vector

from . import _loader

# ---------------------------------------------------------------- library loading

_G = None  # the generated bindings module (set by _load_library, after the checks)
_LIB = None
_LIB_NAME = "bclibc_ffi"  # ctypesgen library name: libbclibc_ffi.so / .dylib, bclibc_ffi.dll
_LOAD_LOCK = threading.Lock()  # serialises the first load when several threads start engines at once


def _library_dir() -> str:
    """Directory holding the native library: ``_native_lib`` of the package, or the directory in the environment variable
    PY_BALLISTICCALC_NATIVE_LIB_DIR when it is set (the same one setup.py takes a prebuilt library from)."""
    override = os.environ.get("PY_BALLISTICCALC_NATIVE_LIB_DIR")
    if override:
        return override
    return str(Path(__file__).with_name("_native_lib"))


def _check_library(G) -> None:
    """Raises ImportError when the library behind the bindings module ``G`` is not the C ABI these bindings were generated
    for: the version rule (same major, library minor >= the bindings'), then the layout rule (the first
    BCLIBCFFI_LAYOUT_FIELD_COUNT values of BCLIBCFFI_get_layout equal sizeof/offsetof of the ctypes structures)."""
    _loader.check_abi_version(G.BCLIBCFFI_get_version(), G.BCLIBCFFI_ABI_VERSION_MAJOR, G.BCLIBCFFI_ABI_VERSION_MINOR)
    try:
        get_layout = G.BCLIBCFFI_get_layout
    except AttributeError:
        raise ImportError(
            "the bclibc_ffi library has no BCLIBCFFI_get_layout: it is older than C ABI v3 and cannot be used with this wrapper"
        ) from None
    count = get_layout(None, 0)
    table = (C.c_int32 * max(count, 0))()
    get_layout(table, count)
    structs = [getattr(G, f"BCLIBCFFI_{name}") for name in _loader.LAYOUT_STRUCTS]
    _loader.check_layout(list(table), structs, G.BCLIBCFFI_LAYOUT_FIELD_COUNT)


def _load_library():
    """Load the native library on first use, check it, and publish the bindings."""
    if _LIB is not None:
        return _LIB
    with _LOAD_LOCK:
        return _load_library_locked()


def _load_library_locked():
    global _LIB, _G
    if _LIB is not None:
        return _LIB
    from ._ctypesgen import ctypes_loader

    ctypes_loader.add_library_search_dirs([_library_dir()])
    from ._ctypesgen import _native_gen as G  # importing the generated module loads the library

    _check_library(G)  # a refused library is not published: the next call tries (and fails) again
    _G = G
    _LIB = G._libs[_LIB_NAME]
    return _LIB


# ---------------------------------------------------------------- trajectory rows

# BCLIBCFFI_TrajectoryData: 15 doubles, the int32 flag and the int32 reserved: 128 bytes on every target (hand-padded in the
# header), read in one call instead of one ctypes descriptor access per field. _check_library compares the layout with the
# library's, so the bytes read are the ones it writes.
_TRAJ_FMT = struct.Struct("15dii")

_tuple_new = tuple.__new__
_obj_new = object.__new__
_FOOT, _FPS, _RAD, _FTLB, _LB = Unit.Foot, Unit.FPS, Unit.Radian, Unit.FootPound, Unit.Pound
_FLAGS: dict[int, TrajFlag] = {}  # TrajFlag(...) of each flag value, looked up once


def _traj_values(v) -> TrajectoryData:
    """A TrajectoryData from the unpacked fields of one BCLIBCFFI_TrajectoryData (the order of the struct).

    TrajectoryData is a NamedTuple: it is built with tuple.__new__ from its fields in order, and the unit objects are
    created inline (object.__new__ and the two attribute stores TrajectoryData._new_feet and the like do), which saves
    the Python-level __new__ with sixteen keyword arguments and ten calls per record.
    """
    flag = _FLAGS.get(v[15])
    if flag is None:
        flag = _FLAGS[v[15]] = TrajFlag(v[15])
    distance = _obj_new(Distance)
    distance._value = v[1] * 12
    distance._defined_units = _FOOT
    velocity = _obj_new(Velocity)
    velocity._value = v[2] * 0.3048  # ft/s to m/s, exact foot (as TrajectoryData._new_fps)
    velocity._defined_units = _FPS
    height = _obj_new(Distance)
    height._value = v[4] * 12
    height._defined_units = _FOOT
    slant_height = _obj_new(Distance)
    slant_height._value = v[5] * 12
    slant_height._defined_units = _FOOT
    drop_angle = _obj_new(Angular)
    drop_angle._value = v[6]
    drop_angle._defined_units = _RAD
    windage = _obj_new(Distance)
    windage._value = v[7] * 12
    windage._defined_units = _FOOT
    windage_angle = _obj_new(Angular)
    windage_angle._value = v[8]
    windage_angle._defined_units = _RAD
    slant_distance = _obj_new(Distance)
    slant_distance._value = v[9] * 12
    slant_distance._defined_units = _FOOT
    angle = _obj_new(Angular)
    angle._value = v[10]
    angle._defined_units = _RAD
    energy = _obj_new(Energy)
    energy._value = v[13]
    energy._defined_units = _FTLB
    ogw = _obj_new(Weight)
    ogw._value = v[14] / 0.000142857143
    ogw._defined_units = _LB
    return _tuple_new(
        TrajectoryData,
        (v[0], distance, velocity, v[3], height, slant_height, drop_angle, windage, windage_angle, slant_distance,
         angle, v[11], v[12], energy, ogw, flag),
    )  # fmt: skip


def _base_data(d) -> BaseTrajData:
    """A BaseTrajData of a BCLIBCFFI_BaseTrajData (the speed of sound in ft/s is its `mach`)."""
    return BaseTrajData(d.time, Vector(d.px, d.py, d.pz), Vector(d.vx, d.vy, d.vz), d.mach)


def _traj(r) -> TrajectoryData:
    # the bytes of the struct through its address: the ctypes structures of PyPy (older releases) and GraalPy do not export the
    # buffer interface that struct.unpack_from(r) would need
    return _traj_values(_TRAJ_FMT.unpack_from(C.string_at(C.addressof(r), _TRAJ_FMT.size)))


# ---------------------------------------------------------------- status to exception (docs/abi_v3/plan.md 2.1, 2.2)


def strip_core_decoration(message: str) -> str:
    """Drops the kind prefix the C++ core puts on some messages ("Value error (X)." -> "X."): the rule of the header
    ("Error messages are verbatim"). The exact prefix, and the LAST ')' of the message (the text after it is kept), when that
    ')' is strictly after the prefix; anything else is returned unchanged."""
    for prefix in ("Value error (", "Runtime error ("):
        if message.startswith(prefix):
            close = message.rfind(")")
            if close > len(prefix):
                return message[len(prefix) : close] + message[close + 1 :]
    return message


def _message(err) -> str:
    return err.message.decode("utf-8", "replace")


def raise_std_error(err) -> None:
    """Raises the exception of a failed sequence, interpolation or set-up call, with the core's text unchanged: DOMAIN and
    INVALID_ARGUMENT are ValueError, OUT_OF_BOUNDS is IndexError, everything else (LOGIC, RUNTIME, the reserved 5, the solver
    kinds, a status a newer minor adds) a RuntimeError. As result.pxd of the extensions."""
    code = err.code
    message = _message(err)
    if code == _G.BCLIBCFFI_ERR_DOMAIN or code == _G.BCLIBCFFI_ERR_INVALID_ARGUMENT:
        raise ValueError(message)
    if code == _G.BCLIBCFFI_ERR_OUT_OF_BOUNDS:
        raise IndexError(message)
    raise RuntimeError(message)


def raise_engine_error(err) -> None:
    """Raises the exception of a failed engine operation: the solver kinds with their payloads (SOLVER_RUNTIME,
    OUT_OF_RANGE, ZERO_FINDING, INTERCEPTION), the rest as raise_std_error. Every message has the core's kind prefix
    stripped (only the messages of the engine_* functions do). As exceptions.pxd of the extensions."""
    G = _G
    code = err.code
    message = strip_core_decoration(_message(err))
    if code == G.BCLIBCFFI_ERR_OUT_OF_RANGE:
        raise OutOfRangeError(Distance.Foot(err.f64_0), Distance.Foot(err.f64_1), Angular.Radian(err.f64_2), message)
    if code == G.BCLIBCFFI_ERR_ZERO_FINDING:
        raise ZeroFindingError(err.f64_0, err.i32_0, Angular.Radian(err.f64_1), message)
    if code == G.BCLIBCFFI_ERR_INTERCEPTION:
        raise InterceptionError(message, (_base_data(err.raw_data), _traj(err.full_data)))
    if code == G.BCLIBCFFI_ERR_SOLVER_RUNTIME:
        raise SolverRuntimeError(message)
    if code == G.BCLIBCFFI_ERR_DOMAIN or code == G.BCLIBCFFI_ERR_INVALID_ARGUMENT:
        raise ValueError(message)
    if code == G.BCLIBCFFI_ERR_OUT_OF_BOUNDS:
        raise IndexError(message)
    raise RuntimeError(message)  # LOGIC, RUNTIME, the reserved 5, a status this wrapper does not know: never success


def _range_error_for_reason(reason: int, trajectory: list):
    """The RangeError of a termination reason of a successful integration, or None when the range was reached.
    NO_TERMINATE (0), HANDLER_REQUESTED_STOP (5) and any other value are not returned by a successful integrate: an error."""
    if reason == 1:  # TARGET_RANGE_REACHED
        return None
    if reason == 2:
        return RangeError(RangeError.MinimumVelocityReached, trajectory)
    if reason == 3:
        return RangeError(RangeError.MaximumDropReached, trajectory)
    if reason == 4:
        return RangeError(RangeError.MinimumAltitudeReached, trajectory)
    raise RuntimeError(f"Unexpected termination reason {reason} of a successful integration")


# ---------------------------------------------------------------- indices and borrowed rows

_INT32_MAX = 2**31 - 1


def _clamp_index(index: int) -> int:
    """A Python index for an int32 parameter: clamped to +-INT32_MAX, so a huge index is out of bounds (IndexError) and does
    not wrap around to a valid one (2**32 would be 0). The library normalises a negative index once."""
    return -_INT32_MAX if index < -_INT32_MAX else min(index, _INT32_MAX)


def _copy_records(pointer, count: int) -> bytes:
    """A copy of the rows `engine_integrate` returned: they are borrowed from the engine and valid only until its next
    integrate, so they are copied while the engine's lock is held, and converted later."""
    if not pointer or count <= 0:
        return b""
    return C.string_at(pointer, count * _TRAJ_FMT.size)


# ---------------------------------------------------------------- the dense trajectory

_KEYS = {  # BCLIBCFFI_BaseTrajInterpKey by attribute name (the Cython layer's _attribute_to_key)
    "time": 0,
    "mach": 1,
    "position.x": 2,
    "position.y": 3,
    "position.z": 4,
    "velocity.x": 5,
    "velocity.y": 6,
    "velocity.z": 7,
}


def _attribute_to_key(key_attribute: str) -> int:
    try:
        return _KEYS[key_attribute]
    except KeyError:
        raise AttributeError(f"Cannot interpolate on '{key_attribute}'") from None


def _destroy_seq(handle) -> None:
    _G.BCLIBCFFI_traj_seq_destroy(handle)


class NativeBaseTrajSeq:
    """A dense trajectory: a BCLIBCFFI_TrajSeq owned by the library, destroyed once when this object is collected.

    The Python-facing items are BaseTrajData built on access (the Cython layer's CythonizedBaseTrajSeq does the same). An
    index outside 32 bits is clamped, so it is out of bounds like any other. The sequence allows concurrent const calls; an
    integrate into it (or append) needs exclusive access, which the engine's lock gives while it integrates.
    """

    def __init__(self):
        G = _G if _LIB is not None else (_load_library() and _G)
        err = G.BCLIBCFFI_Error()
        handle = C.POINTER(G.BCLIBCFFI_TrajSeq)()
        if G.BCLIBCFFI_traj_seq_create(C.byref(handle), C.byref(err)) != 0:
            raise_std_error(err)
        self._handle = handle
        self._finalizer = weakref.finalize(self, _destroy_seq, handle)
        self._finalizer.atexit = False

    def append(self, time, px, py, pz, vx, vy, vz, mach) -> None:
        """Append a new point to the sequence."""
        err = _G.BCLIBCFFI_Error()
        point = _G.BCLIBCFFI_BaseTrajData(time, px, py, pz, vx, vy, vz, mach)
        if _G.BCLIBCFFI_traj_seq_append(self._handle, C.byref(point), C.byref(err)) != 0:
            raise_std_error(err)

    def __len__(self) -> int:
        return _G.BCLIBCFFI_traj_seq_length(self._handle)

    def __getitem__(self, idx: int) -> BaseTrajData:
        """The point at idx. Supports negative indices (normalised once by the library)."""
        err = _G.BCLIBCFFI_Error()
        out = _G.BCLIBCFFI_BaseTrajData()
        if _G.BCLIBCFFI_traj_seq_get(self._handle, _clamp_index(operator.index(idx)), C.byref(out), C.byref(err)) != 0:
            raise_std_error(err)
        return _base_data(out)

    def interpolate_at(self, idx: int, key_attribute: str, key_value: float) -> BaseTrajData:
        """Interpolate using points (idx-1, idx, idx+1) keyed by key_attribute at key_value."""
        key = _attribute_to_key(key_attribute)
        err = _G.BCLIBCFFI_Error()
        out = _G.BCLIBCFFI_BaseTrajData()
        status = _G.BCLIBCFFI_traj_seq_interpolate_at(
            self._handle, _clamp_index(operator.index(idx)), key, key_value, C.byref(out), C.byref(err)
        )
        if status != 0:
            raise_std_error(err)
        return _base_data(out)

    def get_at(self, key_attribute: str, key_value: float, start_from_time=None) -> BaseTrajData:
        """The point where key_attribute == key_value (monotone PCHIP interpolation). With start_from_time > 0 the search
        starts from the first point whose time is >= start_from_time, as HitResult.get_at()."""
        key = _attribute_to_key(key_attribute)
        err = _G.BCLIBCFFI_Error()
        out = _G.BCLIBCFFI_BaseTrajData()
        start = 0.0 if start_from_time is None else float(start_from_time)
        if _G.BCLIBCFFI_traj_seq_get_at(self._handle, key, key_value, start, C.byref(out), C.byref(err)) != 0:
            raise_std_error(err)
        return _base_data(out)

    def get_at_slant_height(self, look_angle_rad: float, value: float) -> BaseTrajData:
        """The point where value == slant height (position.y*cos(a) - position.x*sin(a))."""
        err = _G.BCLIBCFFI_Error()
        out = _G.BCLIBCFFI_BaseTrajData()
        if (
            _G.BCLIBCFFI_traj_seq_get_at_slant_height(self._handle, look_angle_rad, value, C.byref(out), C.byref(err))
            != 0
        ):
            raise_std_error(err)
        return _base_data(out)


# ---------------------------------------------------------------- the engine: lifetime and lock

_METHODS = {"rk4": 0, "euler": 1, "verlet": 2, "rkck": 3, "dopri": 4, "tsit": 5}  # BCLIBCFFI_IntegrationMethod


def _destroy_engine(handle) -> None:
    """The finalizer of an engine: the library's destroy, looked up now. It holds the handle only, never the engine."""
    _G.BCLIBCFFI_engine_destroy(handle)


class _EngineBase:
    """What one engine of the C ABI needs around it: the handle, destroyed exactly once, and a lock.

    The library allows one engine to be used by one thread at a time (see "Thread safety" in the header, and the Cython
    layer's `_acquire`). Every operation of this object runs under ``self._lock``: the config and shot upload, the native
    call, the copy of the borrowed rows and the read of the step statistics. The lock is a plain `threading.Lock`: it is not
    reentrant, and no operation calls another one of the same engine while it holds it. A thread that waits for it does not
    hold the GIL (the native call of the thread that holds it runs without it), so they cannot deadlock.

    The handle is destroyed by ``close()`` or, if that was not called, when the engine is collected: both go through one
    `weakref.finalize`, which runs once.
    """

    _NATIVE_METHOD = "rk4"
    DEFAULT_TIME_STEP = 0.0025
    APEX_IS_MAX_RANGE_RADIANS = float(_PyBaseIntegrationEngine.APEX_IS_MAX_RANGE_RADIANS)
    ALLOWED_ZERO_ERROR_FEET = float(_PyBaseIntegrationEngine.ALLOWED_ZERO_ERROR_FEET)

    def __init__(self, config=None):
        """
        Args:
            config (BaseEngineConfig | BaseEngineConfigDict | None): The engine configuration.
        """
        self._config = create_base_engine_config(config)
        _load_library()
        G = _G
        err = G.BCLIBCFFI_Error()
        handle = C.POINTER(G.BCLIBCFFI_Engine)()
        if G.BCLIBCFFI_engine_create(C.byref(handle), C.byref(err)) != 0:
            raise_std_error(err)  # RUNTIME: out of memory
        self._handle = handle
        self._lock = threading.Lock()
        self._finalizer = weakref.finalize(self, _destroy_engine, handle)
        self._finalizer.atexit = False
        self._mach = self._cd = self._winds = None  # upload buffers, grown when a shot needs more (under the lock)
        self._set_method(_METHODS[self._NATIVE_METHOD])

    def close(self) -> None:
        """Destroys the native engine. Idempotent; later operations raise RuntimeError."""
        with self._lock:
            self._finalizer()

    def __enter__(self):
        return self

    def __exit__(self, *exc) -> None:
        self.close()

    def _check_open(self) -> None:
        if not self._finalizer.alive:
            raise RuntimeError("engine is closed")

    def _set_method(self, method: int) -> None:
        err = _G.BCLIBCFFI_Error()
        with self._lock:
            self._check_open()
            status = _G.BCLIBCFFI_engine_set_method(self._handle, method, C.byref(err))
        if status != 0:
            raise_std_error(err)

    @property
    def integration_step_count(self) -> int:
        """The number of integration steps of the last integration (of any operation)."""
        err = _G.BCLIBCFFI_Error()
        stats = _G.BCLIBCFFI_StepStats()
        with self._lock:
            self._check_open()
            status = _G.BCLIBCFFI_engine_get_step_stats(self._handle, C.byref(stats), C.byref(err))
        if status != 0:
            raise_std_error(err)
        return stats.integration_step_count


# ---------------------------------------------------------------- the engine: config and shot upload


class _ShotUpload(_EngineBase):
    """set_config and set_shot, before every operation (the config is read from the Python object on every call, so a change
    made on an existing instance is seen; the shot is converted into floats in internal units from the Python objects, and the
    library keeps nothing of the arrays after set_shot returns)."""

    def get_calc_step(self) -> float:
        """The integration step: the engine's base step (`DEFAULT_TIME_STEP`) times `cStepMultiplier`."""
        return self.DEFAULT_TIME_STEP * self._config.cStepMultiplier

    def _calc_step(self) -> float:
        """The step to hand to set_shot, or an exception. A `calc_step <= 0` or NaN is replaced by the method's default in
        set_shot, which would hide a bad setting (docs/abi_v3/phase7_gaps.md G10): NaN raises SolverRuntimeError with the text
        of a non-finite integration, 0 or less raises ValueError. Checked before set_config and set_shot."""
        step = self.get_calc_step()
        if math.isnan(step):
            raise SolverRuntimeError(
                "Non-finite integration state (NaN or Inf in position or velocity): check the shot, atmosphere and "
                "configuration inputs"
            )
        if step <= 0.0:
            raise ValueError(f"DEFAULT_TIME_STEP (times cStepMultiplier) must be positive, got {step!r}")
        return step

    def _reserve(self, n_drag: int, n_winds: int) -> None:
        if self._mach is None or len(self._mach) < n_drag:
            self._mach = (C.c_double * n_drag)()
            self._cd = (C.c_double * n_drag)()
        if self._winds is None or len(self._winds) < n_winds:
            self._winds = (_G.BCLIBCFFI_Wind * max(n_winds, 1))()

    def _upload(self, shot_info) -> float:
        """Under the lock: checks the engine is open and the step is valid, then set_config and set_shot. Returns the step."""
        self._check_open()
        step = self._calc_step()
        G = _G
        err = G.BCLIBCFFI_Error()
        config = self._config
        cfg = G.BCLIBCFFI_Config()
        cfg.cStepMultiplier = config.cStepMultiplier
        cfg.cZeroFindingAccuracy = config.cZeroFindingAccuracy
        cfg.cMinimumVelocity = config.cMinimumVelocity
        cfg.cMaximumDrop = config.cMaximumDrop
        cfg.cMaxIterations = operator.index(config.cMaxIterations)  # a float raises TypeError, as it always did
        cfg.cGravityConstant = config.cGravityConstant
        cfg.cMinimumAltitude = config.cMinimumAltitude
        if G.BCLIBCFFI_engine_set_config(self._handle, C.byref(cfg), C.byref(err)) != 0:
            raise_std_error(err)

        ammo = shot_info.ammo
        dm = ammo.dm
        atmo = shot_info.atmo
        weapon = shot_info.weapon
        winds = tuple(shot_info.winds)  # one snapshot: the count and the loop agree
        table = dm.drag_table
        n_drag, n_winds = len(table), len(winds)
        self._reserve(n_drag, n_winds)
        mach, cd, wind_buf = self._mach, self._cd, self._winds
        for i, point in enumerate(table):
            mach[i] = point.Mach
            cd[i] = point.CD
        for i, w in enumerate(winds):
            wind_buf[i].velocity_fps = w.velocity._fps
            wind_buf[i].direction_from_rad = w.direction_from._rad
            wind_buf[i].until_distance_ft = w.until_distance._feet
            wind_buf[i].max_distance_ft = w.MAX_DISTANCE_FEET

        shot = G.BCLIBCFFI_Shot()
        shot.bc = dm.BC
        shot.weight_grain = dm.weight._grain
        shot.diameter_inch = dm.diameter._inch
        shot.length_inch = dm.length._inch
        shot.muzzle_velocity_fps = ammo.get_velocity_for_temp(atmo.powder_temp)._fps
        shot.sight_height_ft = weapon.sight_height._feet
        shot.twist_inch = weapon.twist._inch
        shot.temp_c = atmo._t0
        shot.pressure_hpa = atmo._p0
        shot.altitude_ft = atmo._a0
        shot.humidity = atmo.humidity
        shot.look_angle_rad = shot_info.look_angle._rad
        shot.barrel_elevation_rad = shot_info.barrel_elevation._rad
        shot.barrel_azimuth_rad = shot_info.barrel_azimuth._rad
        shot.cant_angle_rad = shot_info.cant_angle._rad
        shot.latitude_deg = math.nan if shot_info.latitude is None else shot_info.latitude
        shot.azimuth_deg = math.nan if shot_info.azimuth is None else shot_info.azimuth
        shot.calc_step = step
        shot.drag_table_size = n_drag
        shot.wind_count = n_winds
        shot.mach_data = C.cast(mach, C.POINTER(C.c_double))
        shot.cd_data = C.cast(cd, C.POINTER(C.c_double))
        shot.winds = C.cast(wind_buf, C.POINTER(G.BCLIBCFFI_Wind)) if n_winds > 0 else None
        if G.BCLIBCFFI_engine_set_shot(self._handle, C.byref(shot), C.byref(err)) != 0:
            raise_std_error(err)
        return step


# ---------------------------------------------------------------- the engine: operations

_NO_POINT = "Zero-angle fast path did not evaluate a trajectory point"


class _NativeEngine(_ShotUpload):
    """The operations of EngineProtocol, each one an engine_* call of the library under the engine lock."""

    def _after_integrate(self) -> None:
        """Runs under the lock right after a successful integrate (the adaptive engines snapshot their step statistics)."""

    def integrate(
        self, shot_info, max_range, dist_step=None, time_step=0.0, filter_flags=0, dense_output=False, **kwargs
    ) -> HitResult:
        """Integrates the trajectory for the given shot.

        Args:
            shot_info (Shot): The shot information.
            max_range (Distance): Maximum range of the trajectory.
            dist_step (Distance, optional): Distance step for recording RANGE TrajectoryData rows.
            time_step (float, optional): Time step for recording trajectory data.
            filter_flags (TrajFlag | int, optional): Flags to filter trajectory data.
            dense_output (bool, optional): If True, HitResult saves the accepted steps (BaseTrajData) for interpolation.

        Returns:
            HitResult: Object for describing the trajectory.
        """
        G = _G if _LIB is not None else (_load_library() and _G)
        range_limit_ft = max_range._feet
        range_step_ft = dist_step._feet if dist_step is not None else range_limit_ft
        dense = NativeBaseTrajSeq() if dense_output else None
        records = C.POINTER(G.BCLIBCFFI_TrajectoryData)()
        count = C.c_int32()
        reason = C.c_int32()
        err = G.BCLIBCFFI_Error()
        flags = int(filter_flags)
        if not -(2**31) <= flags < 2**31:  # exts types the argument `int` (C int32): OverflowError
            raise OverflowError(f"filter_flags {flags} does not fit in a C int32")
        with self._lock:
            calc_step = self._upload(shot_info)
            status = G.BCLIBCFFI_engine_integrate(
                self._handle,
                range_limit_ft,
                range_step_ft,
                time_step,
                flags,
                dense._handle if dense is not None else None,
                C.byref(records),
                C.byref(count),
                C.byref(reason),
                C.byref(err),
            )
            if status == 0:
                # the rows are the engine's until its next integrate: copy them before the lock is released
                rows = _copy_records(records, count.value)
                self._after_integrate()
        if status != 0:
            raise_engine_error(err)
        trajectory = [_traj_values(v) for v in _TRAJ_FMT.iter_unpack(rows)]
        termination_reason = _range_error_for_reason(reason.value, trajectory)
        props = ShotProps.from_shot(shot_info)
        props.filter_flags = filter_flags
        props.calc_step = calc_step  # Add missing calc_step attribute
        return HitResult(props, trajectory, dense, filter_flags != TrajFlag.NONE, termination_reason)

    def integrate_raw_at(self, shot_info, key_attribute: str, target_value: float):
        """Integrates until `key_attribute` ('time', 'mach', 'position.x', ...) reaches `target_value` and returns the
        interpolated (BaseTrajData, TrajectoryData). Raises InterceptionError (with the last valid point) if it never does."""
        key = _attribute_to_key(key_attribute)
        err = _G.BCLIBCFFI_Error()
        raw = _G.BCLIBCFFI_BaseTrajData()
        full = _G.BCLIBCFFI_TrajectoryData()
        with self._lock:
            self._upload(shot_info)
            status = _G.BCLIBCFFI_engine_integrate_at(
                self._handle, key, target_value, C.byref(raw), C.byref(full), C.byref(err)
            )
        if status != 0:
            raise_engine_error(err)
        return _base_data(raw), _traj(full)

    integrate_at = integrate_raw_at

    def find_apex(self, shot_info) -> TrajectoryData:
        """The trajectory data at the apex, where the vertical velocity goes from positive to negative."""
        err = _G.BCLIBCFFI_Error()
        apex = _G.BCLIBCFFI_BaseTrajData()
        full = _G.BCLIBCFFI_TrajectoryData()
        with self._lock:
            self._upload(shot_info)
            if _G.BCLIBCFFI_engine_find_apex(self._handle, C.byref(apex), C.byref(err)) != 0:
                raise_engine_error(err)
            status = _G.BCLIBCFFI_engine_trajectory_data_from_base(
                self._handle, C.byref(apex), int(TrajFlag.APEX), C.byref(full), C.byref(err)
            )
            if status != 0:
                raise_std_error(err)
        return _traj(full)

    def find_max_range(self, shot_info, angle_bracket_deg=(0, 90)):
        """The maximum slant range along shot_info.look_angle and the launch angle to reach it: (Distance, Angular)."""
        err = _G.BCLIBCFFI_Error()
        result = _G.BCLIBCFFI_MaxRangeResult()
        low, high = float(angle_bracket_deg[0]), float(angle_bracket_deg[1])
        with self._lock:
            self._upload(shot_info)
            status = _G.BCLIBCFFI_engine_find_max_range(
                self._handle, low, high, self.APEX_IS_MAX_RANGE_RADIANS, C.byref(result), C.byref(err)
            )
        if status != 0:
            raise_engine_error(err)
        return Distance.Foot(result.max_range_ft), Angular.Radian(result.angle_at_max_rad)

    def _angle(self, shot_info, call, distance, *extra) -> Angular:
        err = _G.BCLIBCFFI_Error()
        out = C.c_double()
        with self._lock:
            self._upload(shot_info)
            status = call(
                self._handle,
                distance._feet,
                *extra,
                self.APEX_IS_MAX_RANGE_RADIANS,
                self.ALLOWED_ZERO_ERROR_FEET,
                C.byref(out),
                C.byref(err),
            )
        if status != 0:
            raise_engine_error(err)
        return Angular.Radian(out.value)

    def zero_angle(self, shot_info, distance) -> Angular:
        """The barrel elevation that hits the sight line at `distance` (Newton's method, Ridder's as the fallback)."""
        return self._angle(shot_info, _G.BCLIBCFFI_engine_zero_angle_with_fallback, distance)

    def find_zero_angle(self, shot_info, distance, lofted: bool = False) -> Angular:
        """The barrel elevation for `distance` by Ridder's method; `lofted` selects the high arc."""
        return self._angle(shot_info, _G.BCLIBCFFI_engine_find_zero_angle, distance, 1 if lofted else 0)

    def _point(self, shot_info, call, distance, *extra):
        err = _G.BCLIBCFFI_Error()
        result = _G.BCLIBCFFI_ZeroPointResult()
        with self._lock:
            self._upload(shot_info)
            status = call(
                self._handle,
                distance._feet,
                *extra,
                self.APEX_IS_MAX_RANGE_RADIANS,
                self.ALLOWED_ZERO_ERROR_FEET,
                C.byref(result),
                C.byref(err),
            )
            point = result.has_point
            angle = result.angle_rad
            row = _traj(result.point) if status == 0 and point else None
        if status != 0:
            raise_engine_error(err)
        if not point:  # a fast path (a close target, a vertical shot, ...): the angle is valid, there is no point
            raise SolverRuntimeError(_NO_POINT)
        return Angular.Radian(angle), row

    def zero_point(self, shot_info, distance):
        """The zero angle and the trajectory point it was determined at: (Angular, TrajectoryData)."""
        return self._point(shot_info, _G.BCLIBCFFI_engine_zero_point_with_fallback, distance)

    def find_zero_point(self, shot_info, distance, lofted: bool = False):
        """Ridder's method, with the terminal RANGE point of the successful iteration: (Angular, TrajectoryData)."""
        return self._point(shot_info, _G.BCLIBCFFI_engine_find_zero_point, distance, 1 if lofted else 0)

    def error_at_distance(self, shot_info, angle_rad: float, target_x_ft: float, target_y_ft: float):
        """The miss, in feet, of a shot at barrel elevation `angle_rad` against a target at (x, y): (error_ft, BaseTrajData
        of the hit). Not part of EngineProtocol; the search operations are built on it."""
        err = _G.BCLIBCFFI_Error()
        error = C.c_double()
        hit = _G.BCLIBCFFI_BaseTrajData()
        with self._lock:
            self._upload(shot_info)
            status = _G.BCLIBCFFI_engine_error_at_distance(
                self._handle, angle_rad, target_x_ft, target_y_ft, C.byref(error), C.byref(hit), C.byref(err)
            )
        if status != 0:
            raise_engine_error(err)
        return error.value, _base_data(hit)

    def range_for_angle(self, shot_info, angle_rad: float) -> Distance:
        """The slant range of a shot at barrel elevation `angle_rad` (a non-finite integration is an error). Not part of
        EngineProtocol."""
        err = _G.BCLIBCFFI_Error()
        out = C.c_double()
        with self._lock:
            self._upload(shot_info)
            status = _G.BCLIBCFFI_engine_range_for_angle(self._handle, angle_rad, C.byref(out), C.byref(err))
        if status != 0:
            raise_engine_error(err)
        return Distance.Foot(out.value)


# ---------------------------------------------------------------- the engines


class _FixedEngine(_NativeEngine):
    """A fixed-step engine (Euler, RK4, Velocity Verlet)."""


class _AdaptiveEngine(_NativeEngine):
    """An adaptive engine (Cash-Karp, Dormand-Prince, Tsitouras) with SciPy-style tolerances.

    ``relative_tolerance`` and a scalar ``absolute_tolerance`` (both default to 1e-6) are the component-wise error scale of
    scipy.integrate.solve_ivp: ``atol + rtol * max(abs(y), abs(y_new))`` for each of the six state values, then an RMS norm.
    The config dict may carry them as ``relative_tolerance`` and ``absolute_tolerance``.
    """

    def __init__(self, config=None):
        base_config = config
        rtol = atol = 1e-6
        if isinstance(config, dict):
            base_config = config.copy()
            rtol = base_config.pop("relative_tolerance", rtol)
            atol = base_config.pop("absolute_tolerance", atol)
        super().__init__(base_config)
        self._relative_tolerance = 1e-6  # what set_method installed
        self._absolute_tolerance = 1e-6
        self._last_accepted = self._last_rejected = 0
        self.relative_tolerance = rtol
        self.absolute_tolerance = atol

    def _set_tolerances(self, rtol: float, atol: float) -> None:
        err = _G.BCLIBCFFI_Error()
        with self._lock:
            self._check_open()
            status = _G.BCLIBCFFI_engine_set_tolerances(self._handle, rtol, atol, C.byref(err))
        if status != 0:
            raise_std_error(err)

    @property
    def relative_tolerance(self) -> float:
        """SciPy-style relative local-error tolerance (default: ``1e-6``)."""
        return self._relative_tolerance

    @relative_tolerance.setter
    def relative_tolerance(self, value: float) -> None:
        value = float(value)
        if not math.isfinite(value) or value <= 0.0:
            raise ValueError("relative_tolerance must be finite and positive")
        self._set_tolerances(value, self._absolute_tolerance)
        self._relative_tolerance = value

    @property
    def absolute_tolerance(self) -> float:
        """Scalar SciPy-style absolute local-error tolerance (default: ``1e-6``), applied to all six state components."""
        return self._absolute_tolerance

    @absolute_tolerance.setter
    def absolute_tolerance(self, value: float) -> None:
        value = float(value)
        if not math.isfinite(value) or value < 0.0:
            raise ValueError("absolute_tolerance must be finite and non-negative")
        self._set_tolerances(self._relative_tolerance, value)
        self._absolute_tolerance = value

    def _after_integrate(self) -> None:
        err = _G.BCLIBCFFI_Error()
        stats = _G.BCLIBCFFI_StepStats()
        if _G.BCLIBCFFI_engine_get_step_stats(self._handle, C.byref(stats), C.byref(err)) != 0:
            raise_std_error(err)
        self._last_accepted, self._last_rejected = stats.accepted, stats.rejected

    def get_step_stats(self) -> tuple[int, int]:
        """(accepted, rejected) step counts of *this instance's* most recent `integrate()` call, snapshotted under the lock
        right after it returned (a reader on another thread sees the last completed run, not one in progress)."""
        with self._lock:
            self._check_open()
            return self._last_accepted, self._last_rejected


class NativeEulerIntegrationEngine(_FixedEngine):
    """Euler engine run by the bclibc_ffi library (base step 0.5 ft of distance)."""

    _NATIVE_METHOD = "euler"
    DEFAULT_TIME_STEP = 0.5


class NativeRK4IntegrationEngine(_FixedEngine):
    """Runge-Kutta 4 engine run by the bclibc_ffi library (base step 0.0025 s)."""

    _NATIVE_METHOD = "rk4"
    DEFAULT_TIME_STEP = 0.0025


class NativeVelocityVerletIntegrationEngine(_FixedEngine):
    """Velocity Verlet engine run by the bclibc_ffi library (base step 0.001 s)."""

    _NATIVE_METHOD = "verlet"
    DEFAULT_TIME_STEP = 0.001


class NativeCashKarpIntegrationEngine(_AdaptiveEngine):
    """Cash-Karp 5(4) adaptive engine run by the bclibc_ffi library (base step 0.0025 s)."""

    _NATIVE_METHOD = "rkck"
    DEFAULT_TIME_STEP = 0.0025


class NativeDormandPrinceIntegrationEngine(_AdaptiveEngine):
    """Dormand-Prince 5(4) adaptive engine run by the bclibc_ffi library (base step 0.0025 s)."""

    _NATIVE_METHOD = "dopri"
    DEFAULT_TIME_STEP = 0.0025


class NativeTsitourasIntegrationEngine(_AdaptiveEngine):
    """Tsitouras 5(4) adaptive engine run by the bclibc_ffi library (base step 0.0025 s)."""

    _NATIVE_METHOD = "tsit"
    DEFAULT_TIME_STEP = 0.0025
