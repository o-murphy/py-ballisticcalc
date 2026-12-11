# cython: freethreading_compatible=True
"""
Cythonized integration engines: RK4, Euler, Velocity Verlet, Cash-Karp, Dormand-Prince and Tsitouras.

Because storing each step in a bclibc trajectory sequence is practically costless,
we always run with "dense_output=True". The adaptive engines stream accepted intervals directly to trajectory
handlers; scheduled samples and exact physical events are reconstructed from endpoint-Hermite interpolation,
so adaptive step spacing does not define public output rows.
"""
from libc.math cimport isfinite
from libc.stdint cimport int32_t
from py_ballisticcalc_exts._bcffi cimport (
    BCLIBCFFI_INTEGRATION_RK4,
    BCLIBCFFI_INTEGRATION_EULER,
    BCLIBCFFI_INTEGRATION_VELOCITY_VERLET,
    BCLIBCFFI_INTEGRATION_CASH_KARP,
    BCLIBCFFI_INTEGRATION_DORMAND_PRINCE,
    BCLIBCFFI_INTEGRATION_TSITOURAS,
)
from py_ballisticcalc_exts.base_engine cimport CythonizedBaseIntegrationEngine

__all__ = [
    'CythonizedRK4IntegrationEngine',
    'CythonizedEulerIntegrationEngine',
    'CythonizedVelocityVerletIntegrationEngine',
    'CythonizedCashKarpIntegrationEngine',
    'CythonizedDormandPrinceIntegrationEngine',
    'CythonizedTsitourasIntegrationEngine',
]


# @final intentionally omitted: with Py_LIMITED_API (abi3), PyType_FromSpec() enforces
# Py_TPFLAGS_BASETYPE and blocks cross-module Cython subclassing.
cdef class CythonizedRK4IntegrationEngine(CythonizedBaseIntegrationEngine):
    """Cythonized RK4 (Runge-Kutta 4th order) integration engine for ballistic calculations."""

    def __cinit__(self, object config):
        self._DEFAULT_TIME_STEP = 0.0025
        self._set_method(BCLIBCFFI_INTEGRATION_RK4)


# @final intentionally omitted: with Py_LIMITED_API (abi3), PyType_FromSpec() enforces
# Py_TPFLAGS_BASETYPE and blocks cross-module Cython subclassing.
# This class may be subclassed in the future — see engines.pyx for full context.
cdef class CythonizedEulerIntegrationEngine(CythonizedBaseIntegrationEngine):
    """Cythonized Euler integration engine for ballistic calculations."""

    def __cinit__(self, object config):
        self._DEFAULT_TIME_STEP = 0.5  # Match Python's EulerIntegrationEngine.DEFAULT_TIME_STEP
        self._set_method(BCLIBCFFI_INTEGRATION_EULER)


# @final intentionally omitted: with Py_LIMITED_API (abi3), PyType_FromSpec() enforces
# Py_TPFLAGS_BASETYPE and blocks cross-module Cython subclassing.
# This class may be subclassed in the future — see engines.pyx for full context.
cdef class CythonizedVelocityVerletIntegrationEngine(CythonizedBaseIntegrationEngine):
    """Cythonized Velocity Verlet integration engine for ballistic calculations."""

    def __cinit__(self, object config):
        self._DEFAULT_TIME_STEP = 0.001  # Match Python's VelocityVerletIntegrationEngine.DEFAULT_TIME_STEP
        self._set_method(BCLIBCFFI_INTEGRATION_VELOCITY_VERLET)


cdef class CythonizedCashKarpIntegrationEngine(CythonizedBaseIntegrationEngine):
    """Cythonized Cash-Karp (embedded adaptive RK45) integration engine for ballistic calculations."""

    def __cinit__(self, object config):
        # Same base step as RK4 -- this is only the *starting* step Cash-Karp
        # grows/shrinks from via its own adaptive error control, not a
        # separate tuning knob.
        self._DEFAULT_TIME_STEP = 0.0025
        self._relative_tolerance = 1e-6
        self._absolute_tolerance = 1e-6
        self._set_method(BCLIBCFFI_INTEGRATION_CASH_KARP)

    def __init__(self, object config):
        """Configure Cash-Karp with standard engine options and SciPy-style tolerances.

        ``relative_tolerance`` and scalar ``absolute_tolerance`` are both
        Cash-Karp-specific and default to ``1e-6``. They use the same
        component-wise error scale as :func:`scipy.integrate.solve_ivp`:
        ``atol + rtol * max(abs(y), abs(y_new))`` for each of the six position
        and velocity state values, followed by an RMS norm. Lower values always
        require more accepted/attempted steps, but do NOT reliably improve
        accuracy: measured against a 5x-finer fixed-step RK4 reference,
        1e-6 gave both the fewest total steps and the best event-root
        (ZERO/MACH/APEX) accuracy of 1e-6/1e-7/1e-8/1e-9 -- tightening
        further was a pure loss on that data. Don't tighten this default
        without re-measuring first; see `BCLIBC_CashKarpIntegrator::set_relative_tolerance`'s
        own doc comment in bclibc/cash_karp.hpp for the numbers, and
        tests/test_cashkarp.py::test_cashkarp_accuracy_across_tolerances for
        the harness (project issue #350).
        """
        base_config = config
        relative_tolerance = 1e-6
        absolute_tolerance = 1e-6
        if isinstance(config, dict):
            base_config = config.copy()
            relative_tolerance = base_config.pop("relative_tolerance", relative_tolerance)
            absolute_tolerance = base_config.pop("absolute_tolerance", absolute_tolerance)
        self.relative_tolerance = relative_tolerance
        self.absolute_tolerance = absolute_tolerance
        CythonizedBaseIntegrationEngine.__init__(self, base_config)

    @property
    def relative_tolerance(self):
        """SciPy-style relative local-error tolerance (default: ``1e-6``)."""
        return self._relative_tolerance

    @relative_tolerance.setter
    def relative_tolerance(self, double tolerance):
        if not isfinite(tolerance) or tolerance <= 0.0:
            raise ValueError("relative_tolerance must be finite and positive")
        self._set_tolerances(tolerance, self._absolute_tolerance)
        self._relative_tolerance = tolerance

    @property
    def absolute_tolerance(self):
        """Scalar SciPy-style absolute local-error tolerance (default: ``1e-6``).

        It is applied independently to all six state components; it is not a
        separate position or velocity tolerance.
        """
        return self._absolute_tolerance

    @absolute_tolerance.setter
    def absolute_tolerance(self, double tolerance):
        if not isfinite(tolerance) or tolerance < 0.0:
            raise ValueError("absolute_tolerance must be finite and non-negative")
        self._set_tolerances(self._relative_tolerance, tolerance)
        self._absolute_tolerance = tolerance

    def integrate(self, *args, **kwargs):
        """Same as the base engine's `integrate()`, additionally snapshotting
        this call's own step stats (see `get_step_stats()`)."""
        cdef int32_t accepted = 0
        cdef int32_t rejected = 0
        result = CythonizedBaseIntegrationEngine.integrate(self, *args, **kwargs)
        self._get_step_stats(&accepted, &rejected)
        self._last_accepted = accepted
        self._last_rejected = rejected
        return result

    def get_step_stats(self):
        """Returns (accepted, rejected) step counts from *this instance's*
        most recent `integrate()` call -- the fairest comparison against a
        fixed-step method's own `integration_step_count` (which only counts
        accepted/emitted steps for both methods).

        Snapshotted right after `integrate()` returns rather than read live
        from the engine's step stats here so a caller reading
        `get_step_stats()` mid-integration (e.g. from another thread) sees
        the last *completed* run's counts rather than an in-progress one.
        """
        return self._last_accepted, self._last_rejected


cdef class CythonizedDormandPrinceIntegrationEngine(CythonizedBaseIntegrationEngine):
    """Adaptive Dormand--Prince 5(4) engine with SciPy-style tolerances."""
    def __cinit__(self, object config):
        self._DEFAULT_TIME_STEP = 0.0025
        self._relative_tolerance = 1e-6
        self._absolute_tolerance = 1e-6
        self._set_method(BCLIBCFFI_INTEGRATION_DORMAND_PRINCE)

    def __init__(self, object config):
        base_config = config
        rtol, atol = 1e-6, 1e-6
        if isinstance(config, dict):
            base_config = config.copy()
            rtol = base_config.pop('relative_tolerance', rtol)
            atol = base_config.pop('absolute_tolerance', atol)
        self.relative_tolerance = rtol
        self.absolute_tolerance = atol
        CythonizedBaseIntegrationEngine.__init__(self, base_config)

    @property
    def relative_tolerance(self): return self._relative_tolerance

    @relative_tolerance.setter
    def relative_tolerance(self, double value):
        if not isfinite(value) or value <= 0:
            raise ValueError('relative_tolerance must be finite and positive')
        self._set_tolerances(value, self._absolute_tolerance)
        self._relative_tolerance = value

    @property
    def absolute_tolerance(self):
        return self._absolute_tolerance

    @absolute_tolerance.setter
    def absolute_tolerance(self, double value):
        if not isfinite(value) or value < 0:
            raise ValueError('absolute_tolerance must be finite and non-negative')
        self._set_tolerances(self._relative_tolerance, value)
        self._absolute_tolerance = value

    def integrate(self, *args, **kwargs):
        cdef int32_t accepted = 0
        cdef int32_t rejected = 0
        result = CythonizedBaseIntegrationEngine.integrate(self, *args, **kwargs)
        self._get_step_stats(&accepted, &rejected)
        self._last_accepted, self._last_rejected = accepted, rejected
        return result

    def get_step_stats(self): return self._last_accepted, self._last_rejected


cdef class CythonizedTsitourasIntegrationEngine(CythonizedBaseIntegrationEngine):
    """Adaptive Tsitouras 5(4) engine with SciPy-style tolerances."""
    def __cinit__(self, object config):
        self._DEFAULT_TIME_STEP = 0.0025
        self._relative_tolerance = 1e-6
        self._absolute_tolerance = 1e-6
        self._set_method(BCLIBCFFI_INTEGRATION_TSITOURAS)

    def __init__(self, object config):
        base_config = config
        rtol, atol = 1e-6, 1e-6
        if isinstance(config, dict):
            base_config = config.copy()
            rtol = base_config.pop('relative_tolerance', rtol)
            atol = base_config.pop('absolute_tolerance', atol)
        self.relative_tolerance = rtol
        self.absolute_tolerance = atol
        CythonizedBaseIntegrationEngine.__init__(self, base_config)

    @property
    def relative_tolerance(self): return self._relative_tolerance

    @relative_tolerance.setter
    def relative_tolerance(self, double value):
        if not isfinite(value) or value <= 0:
            raise ValueError('relative_tolerance must be finite and positive')
        self._set_tolerances(value, self._absolute_tolerance)
        self._relative_tolerance = value

    @property
    def absolute_tolerance(self):
        return self._absolute_tolerance

    @absolute_tolerance.setter
    def absolute_tolerance(self, double value):
        if not isfinite(value) or value < 0:
            raise ValueError('absolute_tolerance must be finite and non-negative')
        self._set_tolerances(self._relative_tolerance, value)
        self._absolute_tolerance = value

    def integrate(self, *args, **kwargs):
        cdef int32_t accepted = 0
        cdef int32_t rejected = 0
        result = CythonizedBaseIntegrationEngine.integrate(self, *args, **kwargs)
        self._get_step_stats(&accepted, &rejected)
        self._last_accepted, self._last_rejected = accepted, rejected
        return result

    def get_step_stats(self): return self._last_accepted, self._last_rejected
