# cython: freethreading_compatible=True
"""Helpers shared by the modules of the extension: unit and vector constructors, the interpolation keys and the check of
the bclibc C ABI version. The Python objects of a shot are converted in base_engine.pyx, next to the engine that owns
the
buffers the conversion fills."""

import re

from libc.stdint cimport int32_t
from libc.stdlib cimport free, malloc
from py_ballisticcalc_exts._bcffi cimport (
    BCLIBCFFI_ABI_VERSION_MAJOR,
    BCLIBCFFI_ABI_VERSION_MINOR,
    BCLIBCFFI_ABI_VERSION_PATCH,
    BCLIBCFFI_LAYOUT_FIELD_COUNT,
    BCLIBCFFI_INTERP_KEY_TIME,
    BCLIBCFFI_INTERP_KEY_MACH,
    BCLIBCFFI_INTERP_KEY_POS_X,
    BCLIBCFFI_INTERP_KEY_POS_Y,
    BCLIBCFFI_INTERP_KEY_POS_Z,
    BCLIBCFFI_INTERP_KEY_VEL_X,
    BCLIBCFFI_INTERP_KEY_VEL_Y,
    BCLIBCFFI_INTERP_KEY_VEL_Z,
)
from py_ballisticcalc.unit import (
    Angular,
    Distance,
    Unit,
)
from py_ballisticcalc.vector import Vector


cdef object feet_from_c(double val):
    return Distance(val, Unit.Foot)


cdef object rad_from_c(double val):
    return Angular(val, Unit.Radian)


cdef object vector_from_xyz(double x, double y, double z):
    return Vector(x, y, z)


cdef int32_t _attribute_to_key(str key_attribute) except -1:
    if key_attribute == 'time':
        return BCLIBCFFI_INTERP_KEY_TIME
    elif key_attribute == 'mach':
        return BCLIBCFFI_INTERP_KEY_MACH
    elif key_attribute == 'position.x':
        return BCLIBCFFI_INTERP_KEY_POS_X
    elif key_attribute == 'position.y':
        return BCLIBCFFI_INTERP_KEY_POS_Y
    elif key_attribute == 'position.z':
        return BCLIBCFFI_INTERP_KEY_POS_Z
    elif key_attribute == 'velocity.x':
        return BCLIBCFFI_INTERP_KEY_VEL_X
    elif key_attribute == 'velocity.y':
        return BCLIBCFFI_INTERP_KEY_VEL_Y
    elif key_attribute == 'velocity.z':
        return BCLIBCFFI_INTERP_KEY_VEL_Z
    raise AttributeError(f"Cannot interpolate on '{key_attribute}'")


_VERSION_PREFIX = re.compile(r"(\d+)\.(\d+)\.(\d+)")
# what `git describe` appends to the last tag when the checkout is past it: "-<commits since the tag>-g<hash>"
_DESCRIBE_TAIL = re.compile(r"-\d+-g[0-9a-f]+")


cdef int check_abi_version(const char *library_version) except -1:
    """Raises ImportError when the bclibc library is not of this module's ABI major version.

    The rule of docs/abi_v3/plan.md (1.1): the library's version is the numeric MAJOR.MINOR.PATCH prefix of
    BCLIBCFFI_get_version(); it is compatible when MAJOR equals the header's (a newer MINOR only adds functions). A
    string
    without such a prefix is skipped. Until the maintainer tags v3.0.0, a build returns the `git describe` of its
    checkout ("2.2.1-74-g6a17dfc"), which is the previous tag and not the ABI version: a numeric prefix with a describe
    tail and a smaller major is skipped too. This extension compiles the ABI unit into its own modules, so the two
    versions can differ only through a broken build tree; the check is a tripwire for that.
    """
    cdef str version = (<bytes>library_version).decode("ascii", "replace")
    match = _VERSION_PREFIX.match(version)
    if match is None:
        return 0
    major = int(match.group(1))
    minor = int(match.group(2))
    if major == BCLIBCFFI_ABI_VERSION_MAJOR:
        if minor < BCLIBCFFI_ABI_VERSION_MINOR:
            raise ImportError(
                f"bclibc {version} is older than the C ABI {BCLIBCFFI_ABI_VERSION_MAJOR}.{BCLIBCFFI_ABI_VERSION_MINOR}"
                " this extension was built for"
            )
        return 0
    if major < BCLIBCFFI_ABI_VERSION_MAJOR and _DESCRIBE_TAIL.match(version, match.end()) is not None:
        return 0  # a development build before the v3.0.0 tag
    raise ImportError(
        f"bclibc {version} is not of the C ABI {BCLIBCFFI_ABI_VERSION_MAJOR} this extension was built for"
        f" ({BCLIBCFFI_ABI_VERSION_MAJOR}.{BCLIBCFFI_ABI_VERSION_MINOR}.{BCLIBCFFI_ABI_VERSION_PATCH})"
    )


# The layout rule of bclibc_ffi.h ("Versioning and growth", BCLIBCFFI_get_layout): the first
# BCLIBCFFI_LAYOUT_FIELD_COUNT values the library lists equal sizeof/offsetof of the structs this extension was compiled
# against. The extension side of the comparison is a C table built with sizeof() and offsetof() from the header itself
# (the same struct definitions the `_bcffi.pxd` declarations name), in the order of the library's table; the ctypes
# wrapper derives the same numbers from its ctypes structures. Cython has no offsetof of a member, hence the verbatim
# C++ block. The static_assert ties the length of the table to BCLIBCFFI_LAYOUT_FIELD_COUNT: a header that grows the
# table does not build until the list is extended.
cdef extern from *:
    """
    #include <cstddef>
    #include <cstdint>
    #include "bclibc/ffi/bclibc_ffi.h"

    struct BclibcExtsLayoutEntry {
        const char *struct_name;
        const char *what; // "sizeof" or the member name
        int32_t value;
    };

    #define LSIZE(T) {#T, "sizeof", static_cast<int32_t>(sizeof(BCLIBCFFI_##T))},
    #define LOFF(T, m) {#T, #m, static_cast<int32_t>(offsetof(BCLIBCFFI_##T, m))},

    static const BclibcExtsLayoutEntry kBclibcExtsLayout[] = {
    LSIZE(BaseTrajData)
    LOFF(BaseTrajData, time)
    LOFF(BaseTrajData, px)
    LOFF(BaseTrajData, py)
    LOFF(BaseTrajData, pz)
    LOFF(BaseTrajData, vx)
    LOFF(BaseTrajData, vy)
    LOFF(BaseTrajData, vz)
    LOFF(BaseTrajData, mach)
    LSIZE(TrajectoryData)
    LOFF(TrajectoryData, time)
    LOFF(TrajectoryData, distance_ft)
    LOFF(TrajectoryData, velocity_fps)
    LOFF(TrajectoryData, mach)
    LOFF(TrajectoryData, height_ft)
    LOFF(TrajectoryData, slant_height_ft)
    LOFF(TrajectoryData, drop_angle_rad)
    LOFF(TrajectoryData, windage_ft)
    LOFF(TrajectoryData, windage_angle_rad)
    LOFF(TrajectoryData, slant_distance_ft)
    LOFF(TrajectoryData, angle_rad)
    LOFF(TrajectoryData, density_ratio)
    LOFF(TrajectoryData, drag)
    LOFF(TrajectoryData, energy_ft_lb)
    LOFF(TrajectoryData, ogw_lb)
    LOFF(TrajectoryData, flag)
    LOFF(TrajectoryData, reserved)
    LSIZE(Error)
    LOFF(Error, code)
    LOFF(Error, reserved0)
    LOFF(Error, message)
    LOFF(Error, f64_0)
    LOFF(Error, f64_1)
    LOFF(Error, f64_2)
    LOFF(Error, i32_0)
    LOFF(Error, reserved1)
    LOFF(Error, raw_data)
    LOFF(Error, full_data)
    LSIZE(Config)
    LOFF(Config, cStepMultiplier)
    LOFF(Config, cZeroFindingAccuracy)
    LOFF(Config, cMinimumVelocity)
    LOFF(Config, cMaximumDrop)
    LOFF(Config, cMaxIterations)
    LOFF(Config, reserved)
    LOFF(Config, cGravityConstant)
    LOFF(Config, cMinimumAltitude)
    LSIZE(Wind)
    LOFF(Wind, velocity_fps)
    LOFF(Wind, direction_from_rad)
    LOFF(Wind, until_distance_ft)
    LOFF(Wind, max_distance_ft)
    LSIZE(Shot)
    LOFF(Shot, bc)
    LOFF(Shot, weight_grain)
    LOFF(Shot, diameter_inch)
    LOFF(Shot, length_inch)
    LOFF(Shot, muzzle_velocity_fps)
    LOFF(Shot, sight_height_ft)
    LOFF(Shot, twist_inch)
    LOFF(Shot, temp_c)
    LOFF(Shot, pressure_hpa)
    LOFF(Shot, altitude_ft)
    LOFF(Shot, humidity)
    LOFF(Shot, look_angle_rad)
    LOFF(Shot, barrel_elevation_rad)
    LOFF(Shot, barrel_azimuth_rad)
    LOFF(Shot, cant_angle_rad)
    LOFF(Shot, latitude_deg)
    LOFF(Shot, azimuth_deg)
    LOFF(Shot, calc_step)
    LOFF(Shot, drag_table_size)
    LOFF(Shot, wind_count)
    LOFF(Shot, mach_data)
    LOFF(Shot, cd_data)
    LOFF(Shot, winds)
    LSIZE(MaxRangeResult)
    LOFF(MaxRangeResult, max_range_ft)
    LOFF(MaxRangeResult, angle_at_max_rad)
    LSIZE(ZeroPointResult)
    LOFF(ZeroPointResult, angle_rad)
    LOFF(ZeroPointResult, point)
    LOFF(ZeroPointResult, has_point)
    LOFF(ZeroPointResult, reserved)
    LSIZE(ZeroInit)
    LOFF(ZeroInit, status)
    LOFF(ZeroInit, reserved)
    LOFF(ZeroInit, look_angle_rad)
    LOFF(ZeroInit, slant_range_ft)
    LOFF(ZeroInit, target_x_ft)
    LOFF(ZeroInit, target_y_ft)
    LOFF(ZeroInit, start_height_ft)
    LSIZE(StepStats)
    LOFF(StepStats, integration_step_count)
    LOFF(StepStats, accepted)
    LOFF(StepStats, rejected)
    LOFF(StepStats, reserved)
    };

    static_assert(sizeof(kBclibcExtsLayout) / sizeof(kBclibcExtsLayout[0]) == BCLIBCFFI_LAYOUT_FIELD_COUNT,
                  "the layout table of this extension does not list BCLIBCFFI_LAYOUT_FIELD_COUNT values");

    #undef LSIZE
    #undef LOFF

    static inline const BclibcExtsLayoutEntry *bclibc_exts_layout_table(void) { return kBclibcExtsLayout; }
    """
    ctypedef struct BclibcExtsLayoutEntry:
        const char *struct_name
        const char *what
        int32_t value

    const BclibcExtsLayoutEntry *bclibc_exts_layout_table()


cdef int _check_layout_values(const int32_t *values, int32_t count) except -1:
    cdef const BclibcExtsLayoutEntry *ours = bclibc_exts_layout_table()
    cdef int32_t expected = BCLIBCFFI_LAYOUT_FIELD_COUNT
    cdef int32_t index
    if count < expected:
        raise ImportError(
            "the bclibc_ffi library is older than this extension: "
            f"its layout table has {count} values, {expected} expected"
        )
    for index in range(expected):
        if values[index] != ours[index].value:
            struct_name = (<bytes>ours[index].struct_name).decode("ascii")
            what = (<bytes>ours[index].what).decode("ascii")
            what = "sizeof" if what == "sizeof" else f"offset of {what}"
            raise ImportError(
                f"the layout of {struct_name} differs from the library's ({what}: library {values[index]}, "
                f"extension {ours[index].value}): the bindings do not match the library"
            )
    return 0


cdef int check_layout(int32_t (*get_layout)(int32_t *, int32_t) noexcept nogil) except -1:
    """Raises ImportError unless the first BCLIBCFFI_LAYOUT_FIELD_COUNT values of the library's layout table equal
    sizeof/offsetof of the structs of this extension. ``get_layout`` is BCLIBCFFI_get_layout of the module that calls
    this: every module that compiles the core in has its own copy, and it is that copy which is checked. Values beyond
    the count (structs a later minor version appends) are not compared. Runs once per module, at import."""
    cdef int32_t count = get_layout(NULL, 0)
    cdef int32_t *table
    cdef int result
    if count <= 0:
        return _check_layout_values(NULL, 0)
    table = <int32_t *>malloc(<size_t>count * sizeof(int32_t))
    if table == NULL:
        raise MemoryError()
    try:
        get_layout(table, count)
        result = _check_layout_values(table, count)
    finally:
        free(table)
    return result


def _check_layout(values):
    """Runs the layout rule on a sequence of int values as if the library had listed them: returns None or raises
    ImportError. The import-time check of the extension calls the same rule; this is its test entry."""
    cdef list items = [<int32_t>v for v in values]
    cdef Py_ssize_t n = len(items)
    cdef int32_t *table = <int32_t *>malloc((<size_t>n + 1) * sizeof(int32_t))
    cdef Py_ssize_t i
    if table == NULL:
        raise MemoryError()
    try:
        for i in range(n):
            table[i] = items[i]
        _check_layout_values(table, <int32_t>n)
    finally:
        free(table)


def _expected_layout():
    """The layout table the extension expects (sizeof and member offsets, in the order of BCLIBCFFI_get_layout)."""
    cdef const BclibcExtsLayoutEntry *ours = bclibc_exts_layout_table()
    return [ours[i].value for i in range(BCLIBCFFI_LAYOUT_FIELD_COUNT)]
