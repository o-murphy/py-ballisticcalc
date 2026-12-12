# The error path of the bclibc C ABI as the extension sees it (include/bclibc/ffi/bclibc_ffi.h).
#
# Every fallible function returns an int32_t status and fills a BCLIBCFFI_Error. This module maps a status of the
# functions
# that are not engine operations (the sequence, the interpolation and the shot set-up) to a Python exception; the engine
# operations go through raise_engine_error() (exceptions.pxd), which also knows the solver payloads. The table is the
# one
# of docs/abi_v3/plan.md (2.1): DOMAIN and INVALID_ARGUMENT are ValueError, OUT_OF_BOUNDS is IndexError, everything else
# (LOGIC, RUNTIME, the reserved 5 and any status a newer minor version adds) is RuntimeError.
from libc.string cimport strlen
from cpython.unicode cimport PyUnicode_DecodeUTF8
from py_ballisticcalc_exts._bcffi cimport (
    BCLIBCFFI_Error,
    BCLIBCFFI_ERR_DOMAIN,
    BCLIBCFFI_ERR_INVALID_ARGUMENT,
    BCLIBCFFI_ERR_OUT_OF_BOUNDS,
)


cdef inline str error_message(const BCLIBCFFI_Error *err):
    """The core's what() text of the error, verbatim (ASCII)."""
    cdef const char *text = <const char *>err.message
    return PyUnicode_DecodeUTF8(text, strlen(text), "replace")


cdef inline void raise_std_error(const BCLIBCFFI_Error *err):
    """Raises the exception of a failed sequence, interpolation or set-up call, with the core's text unchanged."""
    cdef int code = err.code
    cdef str message = error_message(err)
    if code == BCLIBCFFI_ERR_DOMAIN or code == BCLIBCFFI_ERR_INVALID_ARGUMENT:
        raise ValueError(message)
    if code == BCLIBCFFI_ERR_OUT_OF_BOUNDS:
        raise IndexError(message)
    raise RuntimeError(message)
