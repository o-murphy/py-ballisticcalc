# cython: freethreading_compatible=True
"""Test helper accessors for Cython-specific tests.

This module is NOT part of the public API. The engine of the C ABI is opaque to the extension, so the former accessors of
the core's internal shot (the drag curve, the atmosphere, the stability coefficient) are gone with it; the stateless
helpers of the C ABI and the public engine API cover them. What is left is a factory of the one C struct a test cannot
build from Python.

Import only inside test code.
"""

from libc.stdint cimport int32_t
from py_ballisticcalc_exts.base_engine cimport _range_error_for_reason
from py_ballisticcalc_exts.bind cimport check_abi_version
from py_ballisticcalc_exts.traj_data cimport CythonizedBaseTrajData

__all__ = [
    'make_base_traj_data',
    'abi_version_check',
    'range_error_for_reason',
]


# Small Python factory for tests and convenience
cpdef make_base_traj_data(double time, double px, double py, double pz,
                          double vx, double vy, double vz, double mach):
    cdef CythonizedBaseTrajData data = CythonizedBaseTrajData()
    data._this.time = time
    data._this.px = px
    data._this.py = py
    data._this.pz = pz
    data._this.vx = vx
    data._this.vy = vy
    data._this.vz = vz
    data._this.mach = mach
    return data


cpdef abi_version_check(str version):
    """Runs the import-time version check of the C ABI on a version text: returns None, or raises ImportError."""
    cdef bytes raw = version.encode("ascii")
    check_abi_version(raw)


cpdef range_error_for_reason(int reason):
    """The RangeError (or None) the wrapper builds for the termination reason of a successful integrate."""
    return _range_error_for_reason(<int32_t>reason, [])
