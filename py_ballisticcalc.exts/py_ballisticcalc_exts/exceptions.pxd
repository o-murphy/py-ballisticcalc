# The failures of the engine operations. bclibc never throws: a function returns a status and fills a
# BCLIBCFFI_Error. This
# module turns the solver statuses and their payloads into the py_ballisticcalc.exceptions types; every other status is
# mapped as raise_std_error() (result.pxd) does. Status to exception: docs/abi_v3/plan.md (2.1).

from py_ballisticcalc_exts._bcffi cimport (
    BCLIBCFFI_Error,
    BCLIBCFFI_ERR_SOLVER_RUNTIME,
    BCLIBCFFI_ERR_OUT_OF_RANGE,
    BCLIBCFFI_ERR_ZERO_FINDING,
    BCLIBCFFI_ERR_INTERCEPTION,
    BCLIBCFFI_ERR_DOMAIN,
    BCLIBCFFI_ERR_INVALID_ARGUMENT,
    BCLIBCFFI_ERR_OUT_OF_BOUNDS,
)
from py_ballisticcalc_exts.result cimport error_message
from py_ballisticcalc_exts.traj_data cimport (
    CythonizedBaseTrajData,
    TrajectoryData_from_c,
)
from py_ballisticcalc_exts.bind cimport (
    feet_from_c,
    rad_from_c,
)


cdef inline str strip_core_decoration(str message):
    """Drops the kind prefix the C++ core puts on some messages, to match the pure-Python engines' text.

    "Value error (X)." -> "X." and "Runtime error (X)" -> "X": the exact prefix, and the last ')' of the message
    (the text after it, such as the final period, is kept). Anything else, including the complete messages of
    the zero-finding errors, passes through unchanged. The rule is the one of the header (Error messages are verbatim),
    and it applies to the messages of the engine operations only.

    OutOfRangeError is deliberately NOT normalised: the Python engines report the caller's unit, the C++ core
    feet plus ". Out of range". That difference is intentional and documented.
    """
    cdef str prefix
    cdef Py_ssize_t close
    for prefix in ("Value error (", "Runtime error ("):
        if message.startswith(prefix):
            close = message.rfind(")")
            if close > len(prefix):
                return message[len(prefix):close] + message[close + 1:]
    return message


cdef inline void raise_engine_error(const BCLIBCFFI_Error *err):
    """Raises the py_ballisticcalc exception matching a failed engine operation.

    SOLVER_RUNTIME, OUT_OF_RANGE, ZERO_FINDING and INTERCEPTION -> SolverRuntimeError, OutOfRangeError, ZeroFindingError
    and InterceptionError (the payload of the last valid point is read only for INTERCEPTION); DOMAIN and
    INVALID_ARGUMENT
    -> ValueError, OUT_OF_BOUNDS -> IndexError, anything else (LOGIC, RUNTIME, the reserved 5, an unknown status) ->
    RuntimeError. Every message goes through strip_core_decoration().
    """
    from py_ballisticcalc.exceptions import (
        OutOfRangeError, ZeroFindingError, InterceptionError, SolverRuntimeError,
    )
    cdef int code = err.code
    cdef str message = strip_core_decoration(error_message(err))
    cdef CythonizedBaseTrajData raw_data
    cdef object py_full_data

    if code == BCLIBCFFI_ERR_OUT_OF_RANGE:
        raise OutOfRangeError(
            feet_from_c(err.f64_0),
            feet_from_c(err.f64_1),
            rad_from_c(err.f64_2),
            message,
        )
    elif code == BCLIBCFFI_ERR_ZERO_FINDING:
        raise ZeroFindingError(
            err.f64_0,
            err.i32_0,
            rad_from_c(err.f64_1),
            message,
        )
    elif code == BCLIBCFFI_ERR_INTERCEPTION:
        raw_data = CythonizedBaseTrajData()
        raw_data._this = err.raw_data
        py_full_data = TrajectoryData_from_c(&err.full_data)
        raise InterceptionError(message, (raw_data, py_full_data))
    elif code == BCLIBCFFI_ERR_SOLVER_RUNTIME:
        raise SolverRuntimeError(message)
    elif code == BCLIBCFFI_ERR_DOMAIN or code == BCLIBCFFI_ERR_INVALID_ARGUMENT:
        raise ValueError(message)
    elif code == BCLIBCFFI_ERR_OUT_OF_BOUNDS:
        raise IndexError(message)
    else:
        raise RuntimeError(message)
