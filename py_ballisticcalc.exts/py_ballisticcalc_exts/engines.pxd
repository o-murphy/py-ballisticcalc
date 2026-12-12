# pxd for the engines module: every compiled integration engine (RK4, Euler, Velocity Verlet, Cash-Karp,
# Dormand-Prince, Tsitouras) lives in one extension module. The integration method itself is a value of the C ABI
# (BCLIBCFFI_engine_set_method), set by each class in __cinit__; the adaptive engines keep their tolerances and the
# step counts of their last integrate() in Python-visible state.
from libc.stdint cimport int32_t
from py_ballisticcalc_exts.base_engine cimport CythonizedBaseIntegrationEngine


cdef class CythonizedRK4IntegrationEngine(CythonizedBaseIntegrationEngine):
    pass


cdef class CythonizedEulerIntegrationEngine(CythonizedBaseIntegrationEngine):
    pass


cdef class CythonizedVelocityVerletIntegrationEngine(CythonizedBaseIntegrationEngine):
    pass


cdef class CythonizedCashKarpIntegrationEngine(CythonizedBaseIntegrationEngine):
    cdef double _relative_tolerance
    cdef double _absolute_tolerance
    # Snapshot of the engine's step stats, taken right after this engine's own integrate() call returns.
    cdef int32_t _last_accepted
    cdef int32_t _last_rejected
    cdef int _after_integrate(self) except -1


cdef class CythonizedDormandPrinceIntegrationEngine(CythonizedBaseIntegrationEngine):
    cdef double _relative_tolerance
    cdef double _absolute_tolerance
    cdef int32_t _last_accepted
    cdef int32_t _last_rejected
    cdef int _after_integrate(self) except -1


cdef class CythonizedTsitourasIntegrationEngine(CythonizedBaseIntegrationEngine):
    cdef double _relative_tolerance
    cdef double _absolute_tolerance
    cdef int32_t _last_accepted
    cdef int32_t _last_rejected
    cdef int _after_integrate(self) except -1
