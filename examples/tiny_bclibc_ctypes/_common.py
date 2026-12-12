"""Shared ctypes/FFI plumbing for the tiny_bclibc example engines (see __init__.py).

Not meant to be used directly — import `TinyBclibcSingleIntegrationEngine` from `.sp` or
`TinyBclibcDoubleIntegrationEngine` from `.dp`. See the `tiny_bclibc` package docstring
(`__init__.py`) for the full picture and `CMakeLists.txt` for building the native libraries.

Both engines call `tiny_bclibc_integrate_stream`: tiny_bclibc does the range-step/APEX/MACH/ZERO
filtering AND derived-field computation (density_ratio, drag, spin drift, Coriolis-adjusted
range, slant_height, angles, energy, ogw) in C, and only calls back into Python at the handful
of points actually requested -- not once per raw Tsitouras step. Two gaps against
`BaseIntegrationEngine`'s Python engines are closed here in Python rather than in tiny_bclibc
itself, to keep that library's C surface minimal (it targets bare-metal/MCU embedding, where
code size is a real constraint and neither of these is needed by tiny_bclibc's own native
consumers) -- see `_sort_rows`/`_maybe_finalize` below, cross-checked against bclibc's C++
`BCLIBC_TrajectoryDataFilter` (src/traj_filter.cpp) as the reference implementation:

1. Row ordering: tiny_bclibc_integrate_stream emits rows in the order its internal checks run
   within one accepted interval, not always in strict chronological order across the whole
   stream -- see `_sort_rows`.
2. Finalize: whenever a trajectory ends other than by reaching the requested range,
   tiny_bclibc_integrate_stream's optional out_final_raw parameter exposes the exact terminal
   raw state (regardless of whether the C-side filter emitted a row for it); this is turned
   into a TrajectoryData the same way BCLIBC_TrajectoryDataFilter's destructor does.

dense_output is NOT supported (raises NotImplementedError) -- the C stream only ever delivers
filtered/interpolated rows, never raw per-step BaseTrajData, so there is nothing to populate
HitResult.base_data with.
"""

import ctypes
import math
import os
from functools import lru_cache
from typing import Any, NamedTuple

from typing_extensions import override

from py_ballisticcalc.engines.base_engine import (
    BaseEngineConfigDict,
    BaseIntegrationEngine,
)
from py_ballisticcalc.exceptions import RangeError, SolverRuntimeError, ZeroFindingError
from py_ballisticcalc.logger import logger
from py_ballisticcalc.shot import Shot, ShotProps
from py_ballisticcalc.trajectory_data import HitResult, TrajectoryData, TrajFlag
from py_ballisticcalc.unit import Angular, Distance, Pressure, Temperature, Velocity
from py_ballisticcalc.vector import Vector

__all__ = ("TinyBclibcIntegrationEngineBase",)

_NO_LOFTED = "tiny_bclibc does not support lofted zero search (low zero only)"

# tiny_bclibc/include/tiny_bclibc/base_types.h: TINY_BCLIBC_TerminationReason
_TERM_NO_TERMINATE = 0
_TERM_TARGET_RANGE_REACHED = 1
_TERM_MIN_VELOCITY_REACHED = 2
_TERM_MAX_DROP_REACHED = 3
_TERM_MIN_ALTITUDE_REACHED = 4
_TERM_HANDLER_STOP = 5

_TERM_REASON_MAP = {
    _TERM_MIN_VELOCITY_REACHED: RangeError.MinimumVelocityReached,
    _TERM_MAX_DROP_REACHED: RangeError.MaximumDropReached,
    _TERM_MIN_ALTITUDE_REACHED: RangeError.MinimumAltitudeReached,
}

_TINY_BCLIBC_OK = 0


# ctypes.c_float for a TINY_BCLIBC_SINGLE_PRECISION build, ctypes.c_double otherwise. Typed
# explicitly (as are _Bindings' fields) so type checkers resolve ctypes.POINTER(...) calls to its
# class overload instead of the deprecated string one.
_RealT = type[ctypes.c_float] | type[ctypes.c_double]


class _Bindings(NamedTuple):
    """ctypes mirrors of tiny_bclibc's structs for one precision (see `_make_ctypes_bindings`)."""

    real_t: _RealT
    Wind: type[ctypes.Structure]
    Config: type[ctypes.Structure]
    CurvePoint: type[ctypes.Structure]
    ShotProps: type[ctypes.Structure]
    Shot: type[ctypes.Structure]
    BaseTrajData: type[ctypes.Structure]
    TrajectoryRequest: type[ctypes.Structure]
    TrajResult: type[ctypes.Structure]
    ZeroPointResult: type[ctypes.Structure]
    StreamCb: Any  # ctypes.CFUNCTYPE prototype


@lru_cache(maxsize=None)
def _make_ctypes_bindings(real_t: _RealT) -> _Bindings:
    """Build the ctypes Structure mirrors for one precision (real_t = c_float or c_double).

    Field order/types are taken from
    tiny_bclibc/include/tiny_bclibc/{base_types,traj_data,v3d}.h — every `real_t` field there
    maps to `real_t` here, so the whole struct tree must be regenerated per precision (a float
    build and a double build of tiny_bclibc do not share a struct layout).
    """

    class V3d(ctypes.Structure):
        _fields_ = (("x", real_t), ("y", real_t), ("z", real_t))

    class CurvePoint(ctypes.Structure):
        _fields_ = (("a", real_t), ("b", real_t), ("c", real_t), ("d", real_t))

    class Atmosphere(ctypes.Structure):
        _fields_ = (
            ("t0", real_t),
            ("a0", real_t),
            ("p0", real_t),
            ("mach", real_t),
            ("density_ratio", real_t),
            ("cLowestTempC", real_t),
        )

    class Coriolis(ctypes.Structure):
        _fields_ = (
            ("sin_lat", real_t),
            ("cos_lat", real_t),
            ("sin_az", real_t),
            ("cos_az", real_t),
            ("range_east", real_t),
            ("range_north", real_t),
            ("cross_east", real_t),
            ("cross_north", real_t),
            ("flat_fire_only", ctypes.c_int32),
            ("muzzle_velocity_fps", real_t),
        )

    class Wind(ctypes.Structure):
        _fields_ = (
            ("velocity_fps", real_t),
            ("direction_from_rad", real_t),
            ("until_distance_ft", real_t),
            ("max_distance_ft", real_t),
        )

    class WindSock(ctypes.Structure):
        _fields_ = (
            ("winds", ctypes.POINTER(Wind)),
            ("count", ctypes.c_int32),
            ("current_idx", ctypes.c_int32),
            ("next_range", real_t),
            ("last_vector", V3d),
        )

    class Config(ctypes.Structure):
        _fields_ = (
            ("cStepMultiplier", real_t),
            ("cZeroFindingAccuracy", real_t),
            ("cMinimumVelocity", real_t),
            ("cMaximumDrop", real_t),
            ("cMaxIterations", ctypes.c_int32),
            ("cGravityConstant", real_t),
            ("cMinimumAltitude", real_t),
        )

    class TbShotProps(ctypes.Structure):
        _fields_ = (
            ("bc", real_t),
            ("muzzle_velocity", real_t),
            ("weight", real_t),
            ("diameter", real_t),
            ("length", real_t),
            ("stability_coefficient", real_t),
            ("sight_height", real_t),
            ("twist", real_t),
            ("barrel_elevation", real_t),
            ("barrel_azimuth", real_t),
            ("look_angle", real_t),
            ("cant_cosine", real_t),
            ("cant_sine", real_t),
            ("alt0", real_t),
            ("calc_step", real_t),
            ("atmo", Atmosphere),
            ("coriolis", Coriolis),
            ("wind_sock", WindSock),
            ("cfg", Config),
            ("curve", ctypes.POINTER(CurvePoint)),
            ("mach_list", ctypes.POINTER(real_t)),
            ("curve_count", ctypes.c_int32),
        )

    class TbShot(ctypes.Structure):
        _fields_ = (
            ("bc", real_t),
            ("weight_grain", real_t),
            ("diameter_inch", real_t),
            ("length_inch", real_t),
            ("muzzle_velocity_fps", real_t),
            ("sight_height_ft", real_t),
            ("twist_inch", real_t),
            ("temp_c", real_t),
            ("pressure_hpa", real_t),
            ("altitude_ft", real_t),
            ("humidity", real_t),
            ("mach_data", ctypes.POINTER(real_t)),
            ("cd_data", ctypes.POINTER(real_t)),
            ("drag_table_size", ctypes.c_int32),
            ("winds", ctypes.POINTER(Wind)),
            ("wind_count", ctypes.c_int32),
            ("look_angle_rad", real_t),
            ("barrel_elevation_rad", real_t),
            ("barrel_azimuth_rad", real_t),
            ("cant_angle_rad", real_t),
            ("latitude_deg", real_t),
            ("azimuth_deg", real_t),
            ("config", Config),
        )

    class TbBaseTrajData(ctypes.Structure):
        _fields_ = (
            ("time", real_t),
            ("px", real_t),
            ("py", real_t),
            ("pz", real_t),
            ("vx", real_t),
            ("vy", real_t),
            ("vz", real_t),
            ("mach", real_t),
        )

    class TbTrajectoryRequest(ctypes.Structure):
        _fields_ = (
            ("range_limit_ft", real_t),
            ("range_step_ft", real_t),
            ("time_step", real_t),
            ("filter_flags", ctypes.c_int32),
        )

    class TbTrajResult(ctypes.Structure):
        """Mirrors TINY_BCLIBC_TrajectoryData (named TrajResult here to avoid shadowing
        py_ballisticcalc.trajectory_data.TrajectoryData, which every consumer of this module
        also imports)."""

        _fields_ = (
            ("time", real_t),
            ("distance_ft", real_t),
            ("velocity_fps", real_t),
            ("mach", real_t),
            ("height_ft", real_t),
            ("slant_height_ft", real_t),
            ("drop_angle_rad", real_t),
            ("windage_ft", real_t),
            ("windage_angle_rad", real_t),
            ("slant_distance_ft", real_t),
            ("angle_rad", real_t),
            ("density_ratio", real_t),
            ("drag", real_t),
            ("energy_ft_lb", real_t),
            ("ogw_lb", real_t),
            ("flag", ctypes.c_int32),
        )

    class TbZeroPointResult(ctypes.Structure):
        """Mirrors TINY_BCLIBC_ZeroPointResult."""

        _fields_ = (("angle_rad", real_t), ("point", TbTrajResult))

    stream_cb = ctypes.CFUNCTYPE(ctypes.c_int32, ctypes.POINTER(TbTrajResult), ctypes.c_void_p)

    return _Bindings(
        real_t=real_t,
        Wind=Wind,
        Config=Config,
        CurvePoint=CurvePoint,
        ShotProps=TbShotProps,
        Shot=TbShot,
        BaseTrajData=TbBaseTrajData,
        TrajectoryRequest=TbTrajectoryRequest,
        TrajResult=TbTrajResult,
        ZeroPointResult=TbZeroPointResult,
        StreamCb=stream_cb,
    )


def _find_library_path(env_var: str, precision_flag: str) -> str:
    path = os.environ.get(env_var)
    if path:
        if not os.path.isfile(path):
            raise FileNotFoundError(f"{env_var} is set to '{path}', but no such file exists.")
        return path
    raise FileNotFoundError(
        f"tiny_bclibc shared library not found ({precision_flag}). Build it via the "
        "CMakeLists.txt in this directory (builds both precisions from the bclibc git "
        "submodule already vendored at "
        "py_ballisticcalc.exts/py_ballisticcalc_exts/external/bclibc):\n"
        "  git submodule update --init py_ballisticcalc.exts/py_ballisticcalc_exts/external/bclibc\n"
        "  cmake -B examples/tiny_bclibc_ctypes/build -S examples/tiny_bclibc_ctypes\n"
        "  cmake --build examples/tiny_bclibc_ctypes/build\n"
        f"then set {env_var} to the resulting libtiny_bclibc.so (.dylib/.dll) path."
    )


@lru_cache(maxsize=None)
def _load_library(env_var: str, precision_flag: str, real_t: _RealT) -> ctypes.CDLL:
    b = _make_ctypes_bindings(real_t)
    lib = ctypes.CDLL(_find_library_path(env_var, precision_flag))

    lib.tiny_bclibc_sizeof_shot_props.argtypes = ()
    lib.tiny_bclibc_sizeof_shot_props.restype = ctypes.c_int32
    lib.tiny_bclibc_sizeof_curve_point.argtypes = ()
    lib.tiny_bclibc_sizeof_curve_point.restype = ctypes.c_int32

    c_size = lib.tiny_bclibc_sizeof_shot_props()
    py_size = ctypes.sizeof(b.ShotProps)
    if c_size != py_size:
        raise RuntimeError(
            f"tiny_bclibc ABI mismatch: sizeof(TINY_BCLIBC_ShotProps) is {c_size} bytes in the "
            f"compiled library but {py_size} bytes per this module's ctypes mirror ({precision_flag}). "
            "The library was likely built from a different tiny_bclibc header version, or with "
            "the wrong TINY_BCLIBC_SINGLE_PRECISION setting for this engine; rebuild it to match, "
            "or update the ctypes structures in _common.py."
        )
    c_curve_size = lib.tiny_bclibc_sizeof_curve_point()
    if c_curve_size != ctypes.sizeof(b.CurvePoint):
        raise RuntimeError("tiny_bclibc ABI mismatch: sizeof(TINY_BCLIBC_CurvePoint) differs.")

    lib.tiny_bclibc_build_shot_props.argtypes = (
        ctypes.POINTER(b.Shot),
        ctypes.POINTER(b.CurvePoint),
        ctypes.POINTER(b.ShotProps),
    )
    lib.tiny_bclibc_build_shot_props.restype = ctypes.c_int32

    lib.tiny_bclibc_integrate_stream.argtypes = (
        ctypes.POINTER(b.ShotProps),
        ctypes.POINTER(b.TrajectoryRequest),
        b.StreamCb,
        ctypes.c_void_p,
        ctypes.POINTER(ctypes.c_int32),
        ctypes.POINTER(ctypes.c_int32),
        ctypes.POINTER(b.BaseTrajData),
    )
    lib.tiny_bclibc_integrate_stream.restype = ctypes.c_int32

    lib.tiny_bclibc_find_zero_point.argtypes = (
        ctypes.POINTER(b.ShotProps),
        b.real_t,
        ctypes.POINTER(b.ZeroPointResult),
    )
    lib.tiny_bclibc_find_zero_point.restype = ctypes.c_int32

    lib.tiny_bclibc_find_zero_angle.argtypes = (
        ctypes.POINTER(b.ShotProps),
        b.real_t,
        ctypes.POINTER(b.real_t),
    )
    lib.tiny_bclibc_find_zero_angle.restype = ctypes.c_int32

    lib.tiny_bclibc_last_error.argtypes = ()
    lib.tiny_bclibc_last_error.restype = ctypes.c_char_p

    return lib


def _to_trajectory_data(pt) -> TrajectoryData:
    return TrajectoryData(
        time=pt.time,
        distance=TrajectoryData._new_feet(pt.distance_ft),
        velocity=TrajectoryData._new_fps(pt.velocity_fps),
        mach=pt.mach,
        height=TrajectoryData._new_feet(pt.height_ft),
        slant_height=TrajectoryData._new_feet(pt.slant_height_ft),
        drop_angle=TrajectoryData._new_rad(pt.drop_angle_rad),
        windage=TrajectoryData._new_feet(pt.windage_ft),
        windage_angle=TrajectoryData._new_rad(pt.windage_angle_rad),
        slant_distance=TrajectoryData._new_feet(pt.slant_distance_ft),
        angle=TrajectoryData._new_rad(pt.angle_rad),
        density_ratio=pt.density_ratio,
        drag=pt.drag,
        energy=TrajectoryData._new_ft_lb(pt.energy_ft_lb),
        ogw=TrajectoryData._new_lb(pt.ogw_lb),
        flag=pt.flag,
    )


def _sort_rows(records: list[TrajectoryData]) -> list[TrajectoryData]:
    """Restore strict chronological order without merging same-instant rows.

    tiny_bclibc_integrate_stream emits rows in the order its internal checks run within one
    accepted (Tsitouras) interval -- all RANGE-step rows first, then APEX/MACH/ZERO for that
    same interval -- not strictly by interpolated time: a MACH/ZERO crossing interpolated to
    *before* an already-emitted RANGE row in the same wide interval can arrive after it in
    emission order. A stable sort by time restores global chronological order across the whole
    stream.

    A scheduled sample and a physical event are DELIBERATELY kept as independent rows here,
    even when their interpolated times coincide almost exactly -- merging them into one row
    with combined flags was the historical behavior,
    but it is no longer correct: `HitResult.trajectory`'s own cached_property already performs
    the "annotate the closest scheduled sample with each event's flag" projection generically
    from independent records, so pre-merging here just duplicates (and can conflict with) that
    step. This mirrors `TrajectoryDataFilter.record_step` in `py_ballisticcalc/engines/base_engine.py`
    ("Rows are intentionally not merged by a time tolerance") and bclibc's C++
    `BCLIBC_TrajectoryDataFilter::handle_step`, which both stopped merging for the same reason
    (project issue #350's row-coalescing fix).
    """
    return sorted(records, key=lambda row: row.time)


def _maybe_finalize(
    props: ShotProps, records: list[TrajectoryData], reason: int, final_raw
) -> list[TrajectoryData]:
    """Append the exact terminal point when the trajectory ended other than by reaching range.

    Mirrors BCLIBC_TrajectoryDataFilter's destructor / Python's TrajectoryDataFilter.finalize():
    only skip this when the reason for stopping was simply reaching the requested range (or no
    termination at all, which run_rk4 never actually returns).
    """
    if reason in (_TERM_NO_TERMINATE, _TERM_TARGET_RANGE_REACHED):
        return records
    if records and final_raw.time <= records[-1].time:
        return records
    position = Vector(final_raw.px, final_raw.py, final_raw.pz)
    velocity = Vector(final_raw.vx, final_raw.vy, final_raw.vz)
    _density_ratio, mach = props.get_density_and_mach_for_altitude(position.y)
    final_row = TrajectoryData.from_props(props, final_raw.time, position, velocity, mach, TrajFlag.NONE)
    return [*records, final_row]


class TinyBclibcIntegrationEngineBase(BaseIntegrationEngine):
    """Shared implementation for the single- and double-precision tiny_bclibc engines.

    Subclasses (`TinyBclibcSingleIntegrationEngine`, `TinyBclibcDoubleIntegrationEngine`)
    set `REAL_T` (`ctypes.c_float` or `ctypes.c_double`), `LIB_ENV_VAR` (the env var naming that
    precision's compiled library), and `PRECISION_LABEL` (used in error/log messages).
    Everything else — building the tiny_bclibc Shot/ShotProps, streaming filtered trajectory
    rows via tiny_bclibc_integrate_stream, coalescing/finalizing them, mapping termination
    reasons — is precision-agnostic.
    """

    DEFAULT_TIME_STEP = 0.0025  # matches tiny_bclibc_build_shot_props' calc_step formula

    REAL_T: _RealT
    LIB_ENV_VAR: str
    PRECISION_LABEL: str

    # Subclasses may set this to override BaseEngineConfig's default cZeroFindingAccuracy
    # (5e-6 ft) when the caller doesn't explicitly configure it -- see
    # TinyBclibcSingleIntegrationEngine, whose default is loosened to match float32's
    # representable precision at typical zero distances (mirroring tiny_bclibc's own
    # TINY_BCLIBC_SINGLE_PRECISION zero_angle_newton, which uses the same 1e-3 ft). Without
    # this, BaseIntegrationEngine._zero_angle's primary (fast, damped-Newton) method can
    # never converge tight enough for single precision and always falls back to
    # _find_zero_angle's guaranteed-but-~10-50x-more-expensive golden-section + Ridder's
    # search.
    DEFAULT_ZERO_FINDING_ACCURACY: float | None = None

    def __init__(self, config: BaseEngineConfigDict | None) -> None:
        if self.DEFAULT_ZERO_FINDING_ACCURACY is not None and (
            config is None or "cZeroFindingAccuracy" not in config
        ):
            config = {**(config or {}), "cZeroFindingAccuracy": self.DEFAULT_ZERO_FINDING_ACCURACY}
        super().__init__(config)
        self._b = _make_ctypes_bindings(self.REAL_T)
        self._lib = _load_library(self.LIB_ENV_VAR, self.PRECISION_LABEL, self.REAL_T)
        self.integration_step_count: int = 0
        self.trajectory_count = 0

    @override
    def get_calc_step(self) -> float:
        return super().get_calc_step() * self.DEFAULT_TIME_STEP

    def _build_tiny_shot(self, props: ShotProps):
        """Build a ctypes TINY_BCLIBC_Shot from the current (Python) ShotProps.

        Returns the struct plus a tuple of buffers that must stay alive for as long as the
        struct (and any ShotProps built from it) is in use — tiny_bclibc's ShotProps only
        stores pointers into these arrays, it does not copy them.
        """
        b = self._b
        real_t = b.real_t

        drag_table = props.shot.ammo.dm.drag_table
        n = len(drag_table)
        mach_arr = (real_t * n)(*(dp.Mach for dp in drag_table))
        cd_arr = (real_t * n)(*(dp.CD for dp in drag_table))

        winds = props.winds
        wind_arr = (b.Wind * len(winds))(
            *(
                b.Wind(
                    velocity_fps=w.velocity >> Velocity.FPS,
                    direction_from_rad=w.direction_from >> Angular.Radian,
                    until_distance_ft=w.until_distance >> Distance.Foot,
                    max_distance_ft=w.MAX_DISTANCE_FEET,
                )
                for w in winds
            )
        )

        latitude_deg = props.latitude if props.latitude is not None else math.nan
        azimuth_deg = props.azimuth if props.azimuth is not None else math.nan

        cfg = b.Config(
            cStepMultiplier=self._config.cStepMultiplier,
            cZeroFindingAccuracy=self._config.cZeroFindingAccuracy,
            cMinimumVelocity=self._config.cMinimumVelocity,
            cMaximumDrop=self._config.cMaximumDrop,
            cMaxIterations=self._config.cMaxIterations,
            cGravityConstant=self._config.cGravityConstant,
            cMinimumAltitude=self._config.cMinimumAltitude,
        )

        shot = b.Shot(
            bc=props.bc,
            weight_grain=props.weight_grains,
            diameter_inch=props.diameter_inch,
            length_inch=props.length_inch,
            muzzle_velocity_fps=props.muzzle_velocity_fps,
            sight_height_ft=props.sight_height_ft,
            twist_inch=props.twist_inch,
            temp_c=props.shot.atmo.temperature >> Temperature.Celsius,
            pressure_hpa=props.shot.atmo.pressure >> Pressure.hPa,
            altitude_ft=props.alt0_ft,
            humidity=props.shot.atmo.humidity,
            mach_data=mach_arr,
            cd_data=cd_arr,
            drag_table_size=n,
            winds=wind_arr,
            wind_count=len(winds),
            look_angle_rad=props.look_angle_rad,
            barrel_elevation_rad=props.barrel_elevation_rad,
            barrel_azimuth_rad=props.barrel_azimuth_rad,
            cant_angle_rad=props.shot.cant_angle >> Angular.Radian,
            latitude_deg=latitude_deg,
            azimuth_deg=azimuth_deg,
            config=cfg,
        )
        # Keep the backing arrays alive alongside the struct that points into them.
        return shot, (mach_arr, cd_arr, wind_arr)

    def _zero_edge(self, props: ShotProps, distance: Distance) -> Angular | None:
        """The documented edge cases of the zero search that the compact native solver does not have.

        A zero distance shorter than `ALLOWED_ZERO_ERROR_FEET` is not aimed: the look angle is returned (there is no
        trajectory point for it).  A negative distance is not supported: `ZeroFindingError`.  Otherwise None.
        """
        slant_range_ft = distance >> Distance.Foot
        if abs(slant_range_ft) < self.ALLOWED_ZERO_ERROR_FEET:
            return Angular.Radian(props.look_angle_rad)
        if slant_range_ft < 0.0:
            raise ZeroFindingError(
                slant_range_ft, 0, Angular.Radian(props.barrel_elevation_rad), reason="negative zero distance"
            )
        return None

    def _native_props(self, props: ShotProps):
        """Build tiny_bclibc's ShotProps; returns (tb_props, keepalive) -- the keepalive objects own memory it points to."""
        b = self._b
        tb_shot, _keepalive = self._build_tiny_shot(props)
        curve_buf = (b.CurvePoint * tb_shot.drag_table_size)()
        tb_props = b.ShotProps()
        rc = self._lib.tiny_bclibc_build_shot_props(ctypes.byref(tb_shot), curve_buf, ctypes.byref(tb_props))
        if rc != _TINY_BCLIBC_OK:
            raise SolverRuntimeError(
                f"tiny_bclibc_build_shot_props failed: "
                f"{self._lib.tiny_bclibc_last_error().decode('utf-8', 'replace')}"
            )
        return tb_props, (tb_shot, curve_buf, _keepalive)

    def _native_zero_angle(self, props: ShotProps, distance: Distance) -> Angular:
        """Run tiny_bclibc's native zero-angle search (it also answers the close-target and tiny-distance fast paths)."""
        b = self._b
        tb_props, _keep = self._native_props(props)
        angle = b.real_t()
        rc = self._lib.tiny_bclibc_find_zero_angle(
            ctypes.byref(tb_props), b.real_t(distance >> Distance.Foot), ctypes.byref(angle)
        )
        if rc != _TINY_BCLIBC_OK:
            raise SolverRuntimeError(
                f"tiny_bclibc_find_zero_angle failed: {self._lib.tiny_bclibc_last_error().decode('utf-8', 'replace')}"
            )
        return Angular.Radian(angle.value)

    def _native_zero_point(self, props: ShotProps, distance: Distance) -> tuple[Angular, TrajectoryData]:
        """Run tiny_bclibc's native zero solver for initialized shot properties.

        The point entry fails (TINY_BCLIBC_ERR_RUNTIME, "Zero-angle fast path ...") for a target on one of the zero fast
        paths, where no trajectory point is evaluated; the angle entry is the one that answers those.
        """
        b = self._b
        tb_props, _keep = self._native_props(props)
        result = b.ZeroPointResult()
        rc = self._lib.tiny_bclibc_find_zero_point(
            ctypes.byref(tb_props), b.real_t(distance >> Distance.Foot), ctypes.byref(result)
        )
        if rc != _TINY_BCLIBC_OK:
            raise SolverRuntimeError(
                f"tiny_bclibc_find_zero_point failed: "
                f"{self._lib.tiny_bclibc_last_error().decode('utf-8', 'replace')}"
            )
        return Angular.Radian(result.angle_rad), _to_trajectory_data(result.point)

    @override
    def zero_angle(self, shot_info: Shot, distance: Distance) -> Angular:
        """Find the barrel elevation with the native solver when its domain permits it.

        tiny_bclibc's compact zero solver intentionally has no special cases for a vertical
        shot or a zero at/near the muzzle. Preserve BaseIntegrationEngine's established
        behaviour for those inputs.
        """
        props = self._init_trajectory(shot_info)
        if (edge := self._zero_edge(props, distance)) is not None:
            return edge
        try:
            return self._native_zero_angle(props, distance)
        except SolverRuntimeError:
            return super().zero_angle(shot_info, distance)

    @override
    def zero_point(self, shot_info: Shot, distance: Distance) -> tuple[Angular, TrajectoryData]:
        """Use tiny_bclibc's native zero solver and retain its terminal trajectory point."""
        return self.find_zero_point(shot_info, distance)

    @override
    def find_zero_angle(self, shot_info: Shot, distance: Distance, lofted: bool = False) -> Angular:
        """Native zero-angle: use the same C solver as zero_point/find_zero_point.

        tiny_bclibc has no lofted search (low zero only, by design): `lofted=True` raises NotImplementedError
        instead of silently returning the low angle.  The native solver is the same whichever entry point is
        called; the distinction between zero_angle (Newton primary) and
        find_zero_angle (Ridder's guaranteed) in the C++ original is not exposed here
        because both paths in this binding route through the same native entry point.
        Overriding here is required so that find_zero_angle and find_zero_point agree
        (test_find_zero_point_matches_find_zero_angle), instead of find_zero_angle
        falling back to BaseIntegrationEngine's Python golden-section + Ridder's
        implementation, which would compute a measurably different angle.

        Raises:
            NotImplementedError: If `lofted` is True.
        """
        if lofted:
            raise NotImplementedError(_NO_LOFTED)
        props = self._init_trajectory(shot_info)
        if (edge := self._zero_edge(props, distance)) is not None:
            return edge
        return self._native_zero_angle(props, distance)

    @override
    def find_zero_point(self, shot_info: Shot, distance: Distance, lofted: bool = False) -> tuple[Angular, TrajectoryData]:
        """Native zero-point: same as zero_point, exposes the terminal point.

        Raises:
            NotImplementedError: If `lofted` is True (tiny_bclibc has no lofted search).
            SolverRuntimeError: For a distance shorter than `ALLOWED_ZERO_ERROR_FEET` (no trajectory point, as in the
                base engine).
        """
        if lofted:
            raise NotImplementedError(_NO_LOFTED)
        props = self._init_trajectory(shot_info)
        if self._zero_edge(props, distance) is not None:
            raise SolverRuntimeError("Zero-angle fast path did not evaluate a trajectory point")
        return self._native_zero_point(props, distance)

    @override
    def _integrate(
        self,
        props: ShotProps,
        range_limit_ft: float,
        range_step_ft: float,
        time_step: float = 0.0,
        filter_flags: TrajFlag | int = TrajFlag.NONE,
        dense_output: bool = False,
        **kwargs,
    ) -> HitResult:
        """Create HitResult for the specified shot.

        Runs tiny_bclibc's Tsitouras 5(4) core AND its range-step/APEX/MACH/ZERO filtering (at this
        engine's precision) via tiny_bclibc_integrate_stream, then coalesces/finalizes the
        streamed rows in Python (see module docstring) to match
        `BaseIntegrationEngine`'s other engines' output exactly.
        """
        if dense_output:
            raise NotImplementedError(
                f"{type(self).__name__} doesn't support dense_output (tiny_bclibc_integrate_stream "
                "only delivers filtered rows, no raw per-step data)."
            )
        self.trajectory_count += 1
        props.filter_flags = filter_flags
        b = self._b

        tb_shot, _keepalive = self._build_tiny_shot(props)
        curve_buf = (b.CurvePoint * tb_shot.drag_table_size)()
        tb_props = b.ShotProps()
        rc = self._lib.tiny_bclibc_build_shot_props(ctypes.byref(tb_shot), curve_buf, ctypes.byref(tb_props))
        if rc != _TINY_BCLIBC_OK:
            raise SolverRuntimeError(
                f"tiny_bclibc_build_shot_props failed: "
                f"{self._lib.tiny_bclibc_last_error().decode('utf-8', 'replace')}"
            )

        req = b.TrajectoryRequest(
            range_limit_ft=range_limit_ft,
            range_step_ft=range_step_ft,
            time_step=time_step,
            filter_flags=int(filter_flags),
        )

        records: list[TrajectoryData] = []
        callback_error: list[BaseException] = []

        def _on_point(pt_ptr, _ctx) -> int:  # type: ignore[no-untyped-def]
            try:
                records.append(_to_trajectory_data(pt_ptr.contents))
            except BaseException as exc:  # pylint: disable=broad-except
                callback_error.append(exc)
                return 1
            return 0

        out_total = ctypes.c_int32(0)
        out_reason = ctypes.c_int32(_TERM_NO_TERMINATE)
        out_final_raw = b.BaseTrajData()
        rc = self._lib.tiny_bclibc_integrate_stream(
            ctypes.byref(tb_props),
            ctypes.byref(req),
            b.StreamCb(_on_point),
            None,
            ctypes.byref(out_total),
            ctypes.byref(out_reason),
            ctypes.byref(out_final_raw),
        )

        if callback_error:
            raise callback_error[0]
        if rc != _TINY_BCLIBC_OK:
            raise SolverRuntimeError(
                f"tiny_bclibc_integrate_stream failed: "
                f"{self._lib.tiny_bclibc_last_error().decode('utf-8', 'replace')}"
            )

        records = _sort_rows(records)
        records = _maybe_finalize(props, records, out_reason.value, out_final_raw)

        termination_reason = _TERM_REASON_MAP.get(out_reason.value)
        logger.debug(f"tiny_bclibc ({self.PRECISION_LABEL}) emitted {out_total.value} rows")
        self.integration_step_count += out_total.value
        error = None
        if termination_reason is not None:
            error = RangeError(termination_reason, records)
        return HitResult(props, records, [], filter_flags > 0, error)
