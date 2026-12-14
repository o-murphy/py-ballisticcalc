# pxd for py_ballisticcalc_exts.base_engine

from cpython.pythread cimport PyThread_type_lock
from libc.stdint cimport int32_t
from py_ballisticcalc_exts._bcffi cimport (
    BCLIBCFFI_Config,
    BCLIBCFFI_Engine,
    BCLIBCFFI_Wind,
)


# The RangeError of the termination reason of a successful integration (None when the range was reached)
cdef object _range_error_for_reason(int32_t reason, list trajectory)


cdef class CythonizedBaseIntegrationEngine:

    cdef double _DEFAULT_TIME_STEP

    cdef:
        public object _config
        # The engine descriptor of the C ABI: created in __cinit__, destroyed in __dealloc__. It holds the integrate
        # function (or the adaptive integrator), the config, the shot and the records of the last integration.
        BCLIBCFFI_Engine *_this
        # The config as the last call sent it to the engine: get_calc_step() reads the step multiplier from it.
        BCLIBCFFI_Config _cfg
        # The arrays of the drag table and of the winds that set_shot reads; the engine reuses them from call to call.
        double *_mach_buf
        double *_cd_buf
        BCLIBCFFI_Wind *_wind_buf
        int32_t _drag_cap
        int32_t _wind_cap
        # One operation at a time on the engine and the scratch buffers above (see _acquire in base_engine.pyx)
        PyThread_type_lock _lock

    cdef double get_calc_step(CythonizedBaseIntegrationEngine self)

    # set_config + set_shot of the engine for this call. The engine reads them in every operation that follows.
    cdef int _init_trajectory(
        CythonizedBaseIntegrationEngine self,
        object shot_info
    ) except -1

    # Lock of the engine; _release never raises. _after_integrate runs under the lock after a successful integrate.
    cdef int _acquire(CythonizedBaseIntegrationEngine self) except -1
    cdef void _release(CythonizedBaseIntegrationEngine self) noexcept
    cdef int _after_integrate(CythonizedBaseIntegrationEngine self) except -1

    cdef int _reserve(CythonizedBaseIntegrationEngine self, int32_t n_drag, int32_t n_winds) except -1

    # set_method / set_tolerances / get_step_stats of the engine, for the subclasses of engines.pyx
    cdef int _set_method(CythonizedBaseIntegrationEngine self, int32_t method) except -1
    cdef int _set_tolerances(CythonizedBaseIntegrationEngine self, double rtol, double atol) except -1
    cdef int _get_step_stats(
        CythonizedBaseIntegrationEngine self,
        int32_t *accepted,
        int32_t *rejected,
    ) except -1
