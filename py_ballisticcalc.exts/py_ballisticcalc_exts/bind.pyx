# cython: freethreading_compatible=True
"""Helpers shared by the modules of the extension: unit and vector constructors, the interpolation keys and the check of
the bclibc C ABI version. The Python objects of a shot are converted in base_engine.pyx, next to the engine that owns
the
buffers the conversion fills."""

import re

from libc.stdint cimport int32_t
from py_ballisticcalc_exts._bcffi cimport (
    BCLIBCFFI_ABI_VERSION_MAJOR,
    BCLIBCFFI_ABI_VERSION_MINOR,
    BCLIBCFFI_ABI_VERSION_PATCH,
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
