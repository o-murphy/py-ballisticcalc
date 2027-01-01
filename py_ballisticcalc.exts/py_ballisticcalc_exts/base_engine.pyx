# cython: freethreading_compatible=True
"""
CythonizedBaseIntegrationEngine

The engine is a thin wrapper over the bclibc C ABI: it holds one BCLIBCFFI_Engine, and every operation sets the
config and the shot of the engine from the Python objects (set_config, set_shot) and then calls the one function of
the ABI that does the work. .integrate() asks the library for the records, copies them out of the engine's buffer
and builds the List[TrajectoryData]; with dense_output the steps go into a CythonizedBaseTrajSeq.
"""

from libc.math cimport NAN, isnan
from libc.stdint cimport int32_t
from libc.stdlib cimport malloc, realloc, free
from libc.string cimport memcpy
from cpython.long cimport PyLong_AsLong
from cpython.pythread cimport (
    NOWAIT_LOCK,
    PyThread_acquire_lock,
    PyThread_allocate_lock,
    PyThread_free_lock,
    PyThread_release_lock,
    WAIT_LOCK,
)
from py_ballisticcalc_exts._bcffi cimport (
    BCLIBCFFI_BaseTrajData,
    BCLIBCFFI_Error,
    BCLIBCFFI_MaxRangeResult,
    BCLIBCFFI_Shot,
    BCLIBCFFI_StepStats,
    BCLIBCFFI_TrajectoryData,
    BCLIBCFFI_TrajSeq,
    BCLIBCFFI_Wind,
    BCLIBCFFI_ZeroPointResult,
    BCLIBCFFI_TRAJ_FLAG_APEX,
    BCLIBCFFI_TRAJ_FLAG_NONE,
    BCLIBCFFI_TERM_TARGET_RANGE_REACHED,
    BCLIBCFFI_TERM_MINIMUM_VELOCITY_REACHED,
    BCLIBCFFI_TERM_MAXIMUM_DROP_REACHED,
    BCLIBCFFI_TERM_MINIMUM_ALTITUDE_REACHED,
    BCLIBCFFI_get_version,
    BCLIBCFFI_get_layout,
    BCLIBCFFI_engine_create,
    BCLIBCFFI_engine_destroy,
    BCLIBCFFI_engine_set_method,
    BCLIBCFFI_engine_set_config,
    BCLIBCFFI_engine_set_shot,
    BCLIBCFFI_engine_set_tolerances,
    BCLIBCFFI_engine_get_step_stats,
    BCLIBCFFI_engine_trajectory_data_from_base,
    BCLIBCFFI_engine_integrate,
    BCLIBCFFI_engine_integrate_at,
    BCLIBCFFI_engine_find_apex,
    BCLIBCFFI_engine_find_max_range,
    BCLIBCFFI_engine_zero_angle_with_fallback,
    BCLIBCFFI_engine_find_zero_angle,
    BCLIBCFFI_engine_zero_point_with_fallback,
    BCLIBCFFI_engine_find_zero_point,
)
from py_ballisticcalc_exts.traj_data cimport (
    CythonizedBaseTrajData,
    CythonizedBaseTrajSeq,
    TrajectoryData_from_c,
    TrajectoryData_list_from_c,
)
from py_ballisticcalc_exts.bind cimport (
    feet_from_c,
    rad_from_c,
    _attribute_to_key,
    check_abi_version,
    check_layout,
)
from py_ballisticcalc_exts.exceptions cimport raise_engine_error
from py_ballisticcalc_exts.result cimport raise_std_error, error_message

from py_ballisticcalc.shot import ShotProps
from py_ballisticcalc.engines.base_engine import create_base_engine_config
from py_ballisticcalc.engines.base_engine import BaseIntegrationEngine as _PyBaseIntegrationEngine
from py_ballisticcalc.exceptions import RangeError, SolverRuntimeError
from py_ballisticcalc.trajectory_data import HitResult, TrajectoryData
from py_ballisticcalc.unit import Angular

__all__ = (
    'CythonizedBaseIntegrationEngine',
)

check_abi_version(BCLIBCFFI_get_version())
check_layout(BCLIBCFFI_get_layout)  # once per module, at import: this module's copy of the core against its structs


def _library_layout():
    """The layout table (BCLIBCFFI_get_layout) of the copy of the core compiled into this module, as a list of ints."""
    cdef int32_t count = BCLIBCFFI_get_layout(NULL, 0)
    cdef int32_t *table = <int32_t *>malloc((<size_t>count + 1) * sizeof(int32_t))
    if table == NULL:
        raise MemoryError()
    try:
        BCLIBCFFI_get_layout(table, count)
        return [table[i] for i in range(count)]
    finally:
        free(table)


cdef double _ALLOWED_ZERO_ERROR_FEET = _PyBaseIntegrationEngine.ALLOWED_ZERO_ERROR_FEET
cdef double _APEX_IS_MAX_RANGE_RADIANS = _PyBaseIntegrationEngine.APEX_IS_MAX_RANGE_RADIANS


cdef object _range_error_for_reason(int32_t reason, list trajectory):
    """The RangeError of a termination reason of a successful integration, or None when the range was reached.

    TARGET_RANGE_REACHED is the normal end; 2, 3 and 4 are the three ways a trajectory stops short. NO_TERMINATE (0),
    HANDLER_REQUESTED_STOP (5) and any other value are not returned by a successful integrate: an error, not a silent
    end.
    """
    if reason == BCLIBCFFI_TERM_TARGET_RANGE_REACHED:
        return None
    if reason == BCLIBCFFI_TERM_MINIMUM_VELOCITY_REACHED:
        return RangeError(RangeError.MinimumVelocityReached, trajectory)
    if reason == BCLIBCFFI_TERM_MAXIMUM_DROP_REACHED:
        return RangeError(RangeError.MaximumDropReached, trajectory)
    if reason == BCLIBCFFI_TERM_MINIMUM_ALTITUDE_REACHED:
        return RangeError(RangeError.MinimumAltitudeReached, trajectory)
    raise RuntimeError(f"Unexpected termination reason {reason} of a successful integration")


cdef class CythonizedBaseIntegrationEngine:
    """Implements EngineProtocol"""

    # Expose Python-visible constants to match BaseIntegrationEngine API
    APEX_IS_MAX_RANGE_RADIANS = float(_APEX_IS_MAX_RANGE_RADIANS)
    ALLOWED_ZERO_ERROR_FEET = float(_ALLOWED_ZERO_ERROR_FEET)

    def __init__(self, object config):
        """
        Initializes the engine with the given configuration.

        Args:
            config (BaseEngineConfig): The engine configuration.

        IMPORTANT:
            Avoid calling Python functions inside __init__!
            __init__ is called after __cinit__, so any memory allocated in __cinit__
            that is not referenced in Python will be leaked if __init__ raises an exception.
        """

        self._config = create_base_engine_config(config)

    def __cinit__(self, object config):
        """
        C-level initializer for the engine.
        Creates the engine of the C ABI; the subclasses set the integration method.

        NOTE:
            The engine of the C ABI is created here and destroyed in __dealloc__.
        """
        cdef BCLIBCFFI_Error err
        self._DEFAULT_TIME_STEP = 1.0
        self._this = NULL
        self._mach_buf = NULL
        self._cd_buf = NULL
        self._wind_buf = NULL
        self._drag_cap = 0
        self._wind_cap = 0
        self._lock = PyThread_allocate_lock()
        if self._lock == NULL:
            raise MemoryError("cannot allocate the engine lock")
        if BCLIBCFFI_engine_create(&self._this, &err) != 0:
            self._this = NULL
            raise MemoryError(error_message(&err))

    def __dealloc__(CythonizedBaseIntegrationEngine self):
        """Frees any allocated resources."""
        BCLIBCFFI_engine_destroy(self._this)  # NULL-safe
        self._this = NULL
        free(self._mach_buf)
        free(self._cd_buf)
        free(self._wind_buf)
        if self._lock != NULL:
            PyThread_free_lock(self._lock)
            self._lock = NULL

    cdef int _acquire(CythonizedBaseIntegrationEngine self) except -1:
        """Takes the engine lock: one operation at a time on an engine descriptor and its shared scratch buffers.

        The C ABI engine is single-threaded (one engine per thread) and the wrapper reuses its own buffers from call to
        call, so two threads on one Python engine object would corrupt each other. The lock is a plain OS lock, not a
        critical section: it must stay held while the operation runs without the GIL. A thread that has to wait gives
        up the GIL first (the thread that holds the lock may need it to finish), so the two cannot deadlock. The lock
        is not reentrant: no operation calls another one of the same engine while it holds the lock.
        """
        if not PyThread_acquire_lock(self._lock, NOWAIT_LOCK):
            with nogil:
                PyThread_acquire_lock(self._lock, WAIT_LOCK)
        return 0

    cdef void _release(CythonizedBaseIntegrationEngine self) noexcept:
        PyThread_release_lock(self._lock)

    cdef int _after_integrate(CythonizedBaseIntegrationEngine self) except -1:
        """Runs under the engine lock right after a successful integrate (the adaptive engines snapshot their stats)."""
        return 0

    @property
    def DEFAULT_TIME_STEP(CythonizedBaseIntegrationEngine self):
        return self._DEFAULT_TIME_STEP

    @DEFAULT_TIME_STEP.setter
    def DEFAULT_TIME_STEP(CythonizedBaseIntegrationEngine self, double value):
        self._DEFAULT_TIME_STEP = value

    @property
    def integration_step_count(self) -> int:
        """
        Gets the number of integration steps performed in the last integration.

        Returns:
            int: The number of integration steps.
        """
        cdef BCLIBCFFI_StepStats stats
        cdef BCLIBCFFI_Error err
        cdef int32_t status
        self._acquire()
        try:
            status = BCLIBCFFI_engine_get_step_stats(self._this, &stats, &err)
        finally:
            self._release()
        if status != 0:
            raise_std_error(&err)
        return stats.integration_step_count

    cdef double get_calc_step(CythonizedBaseIntegrationEngine self):
        """Gets the calculation step size in feet."""
        return self.DEFAULT_TIME_STEP * self._cfg.cStepMultiplier

    cdef int _set_method(CythonizedBaseIntegrationEngine self, int32_t method) except -1:
        cdef BCLIBCFFI_Error err
        if BCLIBCFFI_engine_set_method(self._this, method, &err) != 0:
            raise_std_error(&err)
        return 0

    cdef int _set_tolerances(CythonizedBaseIntegrationEngine self, double rtol, double atol) except -1:
        cdef BCLIBCFFI_Error err
        cdef int32_t status
        self._acquire()
        try:
            status = BCLIBCFFI_engine_set_tolerances(self._this, rtol, atol, &err)
        finally:
            self._release()
        if status != 0:
            raise_std_error(&err)
        return 0

    cdef int _get_step_stats(
        CythonizedBaseIntegrationEngine self,
        int32_t *accepted,
        int32_t *rejected,
    ) except -1:
        cdef BCLIBCFFI_StepStats stats
        cdef BCLIBCFFI_Error err
        if BCLIBCFFI_engine_get_step_stats(self._this, &stats, &err) != 0:
            raise_std_error(&err)
        accepted[0] = stats.accepted
        rejected[0] = stats.rejected
        return 0

    def find_max_range(self, object shot_info, tuple angle_bracket_deg = (0, 90)):
        """
        Finds the maximum range along shot_info.look_angle,
        and the launch angle to reach it.

        Args:
            shot_info (Shot): The shot information.
            angle_bracket_deg (Tuple[float, float], optional):
                The angle bracket in degrees to search for max range. Defaults to (0, 90).

        Returns:
            Tuple[Distance, Angular]: The maximum slant range and the launch angle to reach it.
        """
        cdef double low_angle_deg = angle_bracket_deg[0]
        cdef double high_angle_deg = angle_bracket_deg[1]
        cdef BCLIBCFFI_MaxRangeResult res
        cdef BCLIBCFFI_Error err
        cdef int32_t status
        self._acquire()
        try:
            self._init_trajectory(shot_info)
            with nogil:
                status = BCLIBCFFI_engine_find_max_range(
                    self._this, low_angle_deg, high_angle_deg, _APEX_IS_MAX_RANGE_RADIANS, &res, &err)
            if status != 0:
                raise_engine_error(&err)
            return feet_from_c(res.max_range_ft), rad_from_c(res.angle_at_max_rad)
        finally:
            self._release()

    def find_zero_angle(self, object shot_info, object distance, bint lofted = False):
        """
        Finds the barrel elevation needed to hit sight line at a specific distance,
        using unimodal root-finding that is guaranteed to succeed if a solution exists.

        Args:
            shot_info (Shot): The shot information.
            distance (Distance): The distance to the target.
            lofted (bool): Whether the shot is lofted.

        Returns:
            Angular: The required barrel elevation angle.
        """
        cdef double feet = distance._feet
        cdef double angle_out = 0.0
        cdef BCLIBCFFI_Error err
        cdef int32_t status
        self._acquire()
        try:
            self._init_trajectory(shot_info)
            with nogil:
                status = BCLIBCFFI_engine_find_zero_angle(
                    self._this, feet, lofted, _APEX_IS_MAX_RANGE_RADIANS, _ALLOWED_ZERO_ERROR_FEET, &angle_out, &err)
            if status != 0:
                raise_engine_error(&err)
            return rad_from_c(angle_out)
        finally:
            self._release()

    def find_zero_point(self, object shot_info, object distance, bint lofted = False):
        """Find a zero trajectory and return its solved angle and terminal point.

        The returned point is the terminal ``RANGE`` point evaluated by the
        successful zero-finding iteration. No final trajectory integration is
        performed after the angle is found.

        Args:
            shot_info: The shot information.
            distance: Slant distance to the target.
            lofted: If True, find the higher trajectory that hits the zero point.

        Returns:
            The solved barrel elevation and the terminal RANGE point from the
            successful zero-finding iteration.

        Raises:
            SolverRuntimeError: If a zero-angle fast path did not integrate a
                trajectory and therefore has no trajectory point to return.
        """
        cdef BCLIBCFFI_ZeroPointResult result
        cdef double feet = distance._feet
        cdef BCLIBCFFI_Error err
        cdef int32_t status
        self._acquire()
        try:
            self._init_trajectory(shot_info)
            with nogil:
                status = BCLIBCFFI_engine_find_zero_point(
                    self._this, feet, lofted, _APEX_IS_MAX_RANGE_RADIANS, _ALLOWED_ZERO_ERROR_FEET, &result, &err)
            if status != 0:
                raise_engine_error(&err)
            if not result.has_point:
                raise SolverRuntimeError("Zero-angle fast path did not evaluate a trajectory point")
            return rad_from_c(result.angle_rad), TrajectoryData_from_c(&result.point)
        finally:
            self._release()

    def find_apex(self, object shot_info) -> TrajectoryData:
        """
        Finds the apex of the trajectory, where apex is defined as the point
        where the vertical component of velocity goes from positive to negative.

        Args:
            shot_info (Shot): The shot information.

        Returns:
            TrajectoryData: The trajectory data at the apex.
        """
        cdef BCLIBCFFI_BaseTrajData apex
        cdef BCLIBCFFI_TrajectoryData full_data
        cdef BCLIBCFFI_Error err
        cdef int32_t status
        self._acquire()
        try:
            self._init_trajectory(shot_info)
            with nogil:
                status = BCLIBCFFI_engine_find_apex(self._this, &apex, &err)
            if status != 0:
                raise_engine_error(&err)
            if BCLIBCFFI_engine_trajectory_data_from_base(
                    self._this, &apex, BCLIBCFFI_TRAJ_FLAG_APEX, &full_data, &err) != 0:
                raise_std_error(&err)
            return TrajectoryData_from_c(&full_data)
        finally:
            self._release()

    def zero_angle(
        CythonizedBaseIntegrationEngine self,
        object shot_info,
        object distance
    ) -> Angular:
        """
        Finds the barrel elevation needed to hit sight line at a specific distance.
        First tries iterative approach; if that fails falls back on _find_zero_angle.

        Args:
            shot_info (Shot): The shot information.
            distance (Distance): The distance to the target.

        Returns:
            Angular: Barrel elevation to hit height zero at zero distance along sight line
        """
        cdef double feet = distance._feet
        cdef double result = 0.0
        cdef BCLIBCFFI_Error err
        cdef int32_t status
        self._acquire()
        try:
            self._init_trajectory(shot_info)
            with nogil:
                status = BCLIBCFFI_engine_zero_angle_with_fallback(
                    self._this, feet, _APEX_IS_MAX_RANGE_RADIANS, _ALLOWED_ZERO_ERROR_FEET, &result, &err)
            if status != 0:
                raise_engine_error(&err)
            return rad_from_c(result)
        finally:
            self._release()

    def zero_point(self, object shot_info, object distance):
        """Return the zero angle and the trajectory point used to determine it.

        This is the terminal ``RANGE`` point from the successful zero-finding
        iteration. It performs no final re-integration after finding the
        angle, so callers receive both the zero geometry and its ballistic
        state from one solve.

        Args:
            shot_info: The shot information.
            distance: Slant distance to the zero point.

        Returns:
            A pair of the lower-arc barrel elevation and the trajectory point
            from the successful zero-finding iteration.

        Raises:
            SolverRuntimeError: If a zero-angle fast path did not integrate a
                trajectory and therefore has no trajectory point to return.
        """
        cdef BCLIBCFFI_ZeroPointResult result
        cdef double feet = distance._feet
        cdef BCLIBCFFI_Error err
        cdef int32_t status
        self._acquire()
        try:
            self._init_trajectory(shot_info)
            with nogil:
                status = BCLIBCFFI_engine_zero_point_with_fallback(
                    self._this, feet, _APEX_IS_MAX_RANGE_RADIANS, _ALLOWED_ZERO_ERROR_FEET, &result, &err)
            if status != 0:
                raise_engine_error(&err)
            if not result.has_point:
                raise SolverRuntimeError("Zero-angle fast path did not evaluate a trajectory point")
            return rad_from_c(result.angle_rad), TrajectoryData_from_c(&result.point)
        finally:
            self._release()

    def integrate(
        CythonizedBaseIntegrationEngine self,
        object shot_info,
        object max_range,
        object dist_step = None,
        double time_step = 0.0,
        int filter_flags = 0,
        bint dense_output = False,
        **kwargs
    ) -> HitResult:
        """
        Integrates the trajectory for the given shot.

        Args:
            shot_info (Shot): The shot information.
            max_range (Distance):
                Maximum range of the trajectory (if float then treated as feet).
            dist_step (Optional[Distance]):
                Distance step for recording RANGE TrajectoryData rows.
            time_step (float, optional):
                Time step for recording trajectory data. Defaults to 0.0.
            filter_flags (Union[TrajFlag, int], optional):
                Flags to filter trajectory data. Defaults to TrajFlag.RANGE.
            dense_output (bool, optional):
                If True, HitResult will save BaseTrajData for interpolating TrajectoryData.

        Returns:
            HitResult: Object for describing the trajectory.
        """
        cdef:
            object props
            object termination_reason = None
            list[object] trajectory = None
            double range_limit_ft = max_range._feet
            double range_step_ft = dist_step._feet if dist_step is not None else range_limit_ft
            CythonizedBaseTrajSeq dense_trajectory = None
            BCLIBCFFI_TrajSeq *dense_ptr = NULL
            const BCLIBCFFI_TrajectoryData *records = NULL
            # our copy of the records: the engine's buffer is valid until its next integrate
            BCLIBCFFI_TrajectoryData *rows = NULL
            int32_t count = 0
            int32_t reason = 0
            int32_t status
            double calc_step_ft
            BCLIBCFFI_Error err

        if dense_output:
            dense_trajectory = CythonizedBaseTrajSeq()
            dense_ptr = dense_trajectory._this

        # The engine lock covers the config and shot upload, the integration, the copy-out of the borrowed records and
        # the stats snapshot of the adaptive engines; the Python objects are built after it is released.
        self._acquire()
        try:
            self._init_trajectory(shot_info)
            calc_step_ft = self.get_calc_step()

            with nogil:
                status = BCLIBCFFI_engine_integrate(
                    self._this,
                    range_limit_ft,
                    range_step_ft,
                    time_step,
                    filter_flags,
                    dense_ptr,
                    &records,
                    &count,
                    &reason,
                    &err,
                )
                if status == 0 and count > 0:
                    # The rows live in the engine until its next integrate (or its destruction). Copy them before
                    # anything that can run Python code or another thread's call on this engine.
                    rows = <BCLIBCFFI_TrajectoryData *>malloc(<size_t>count * sizeof(BCLIBCFFI_TrajectoryData))
                    if rows != NULL:
                        memcpy(rows, records, <size_t>count * sizeof(BCLIBCFFI_TrajectoryData))
            if status == 0:
                self._after_integrate()
        finally:
            self._release()
        if status != 0:
            raise_engine_error(&err)
        if count > 0 and rows == NULL:
            raise MemoryError()

        try:
            trajectory = TrajectoryData_list_from_c(rows, count)
        finally:
            free(rows)

        termination_reason = _range_error_for_reason(reason, trajectory)

        props = ShotProps.from_shot(shot_info)
        props.filter_flags = filter_flags
        props.calc_step = calc_step_ft  # Add missing calc_step attribute
        return HitResult(
            props,
            trajectory,
            dense_trajectory if dense_output else None,
            filter_flags != BCLIBCFFI_TRAJ_FLAG_NONE,
            termination_reason
        )

    def integrate_raw_at(
        CythonizedBaseIntegrationEngine self,
        object shot_info,
        str key_attribute,
        double target_value
    ) -> tuple[CythonizedBaseTrajData, TrajectoryData]:
        """
        Integrates the trajectory until a specified attribute reaches a target value
        and returns the interpolated data point.

        This method initializes the trajectory using the provided shot information,
        performs integration using the engine's 'integrate_at' operation of the C ABI,
        and handles the conversion of the C results back to Python objects.

        Args:
            shot_info (object): Information required to initialize the trajectory
                (e.g., muzzle velocity, drag model).
            key_attribute (str): The name of the attribute to track, such as
                'time', 'mach', or a vector component like 'position.z'.
            target_value (float): The value the 'key_attribute' must reach for
                the integration to stop and interpolation to occur.

        Returns:
            tuple[CythonizedBaseTrajData, TrajectoryData]:
                A tuple containing:
                - CythonizedBaseTrajData: The interpolated raw data point.
                - TrajectoryData: The fully processed trajectory data point.

        Raises:
            InterceptionError: If the underlying integration fails to find
                the target point (e.g., due to insufficient range or data issues).
            SolverRuntimeError: If some other internal error occured
        """
        cdef int32_t key = _attribute_to_key(key_attribute)
        cdef CythonizedBaseTrajData raw_data = CythonizedBaseTrajData()
        cdef BCLIBCFFI_TrajectoryData full_data
        cdef BCLIBCFFI_Error err
        cdef int32_t status

        self._acquire()
        try:
            self._init_trajectory(shot_info)
            with nogil:
                status = BCLIBCFFI_engine_integrate_at(self._this, key, target_value, &raw_data._this, &full_data, &err)
            if status != 0:
                raise_engine_error(&err)

            return raw_data, TrajectoryData_from_c(&full_data)
        finally:
            self._release()

    cdef int _init_trajectory(
        CythonizedBaseIntegrationEngine self,
        object shot_info
    ) except -1:
        """
        Sends the engine's config and the shot to the engine (set_config, set_shot).

        The config is read from the Python object on every call, so a change made on an existing instance is seen.
        The shot
        is converted into floats in internal units here, from the Python objects; the library builds the drag curve, the
        wind sock and the rest of its shot from them, and keeps nothing of the arrays after set_shot returns.

        Args:
            shot_info (Shot): Information about the shot.
        """
        cdef BCLIBCFFI_Error err
        cdef BCLIBCFFI_Shot shot
        cdef object ammo, dm, atmo, weapon, winds_py, velocity_obj, w
        cdef list table_data
        cdef int32_t n_drag, n_winds, i
        cdef object config = self._config
        cdef long max_iterations

        # hack to reload config if it was changed explicit on existed instance
        self._cfg.cStepMultiplier = config.cStepMultiplier
        self._cfg.cZeroFindingAccuracy = config.cZeroFindingAccuracy
        self._cfg.cMinimumVelocity = config.cMinimumVelocity
        self._cfg.cMaximumDrop = config.cMaximumDrop
        max_iterations = PyLong_AsLong(config.cMaxIterations)  # a float raises TypeError here, as it always did
        self._cfg.cMaxIterations = <int32_t>max_iterations
        self._cfg.reserved = 0
        self._cfg.cGravityConstant = config.cGravityConstant
        self._cfg.cMinimumAltitude = config.cMinimumAltitude
        if BCLIBCFFI_engine_set_config(self._this, &self._cfg, &err) != 0:
            raise_std_error(&err)

        # Cache Python object intermediates: Cython may omit DECREF for temporaries in chained attribute expressions
        # (e.g. shot_info.ammo.dm.BC), leaking the intermediate objects on exception paths.
        ammo = shot_info.ammo
        dm = ammo.dm
        atmo = shot_info.atmo
        weapon = shot_info.weapon
        # Shot.winds returns tuple(self._winds) -- a new tuple on every access. Cache once so len() and the loop see
        # the same
        # snapshot (under freethreading a concurrent mutation between two accesses would make wind_count disagree
        # with the
        # array that is filled).
        winds_py = shot_info.winds
        velocity_obj = ammo.get_velocity_for_temp(atmo.powder_temp)

        table_data = dm.drag_table
        n_drag = <int32_t>len(table_data)
        n_winds = <int32_t>len(winds_py)
        self._reserve(n_drag, n_winds)
        for i in range(n_drag):
            self._mach_buf[i] = table_data[i].Mach
            self._cd_buf[i] = table_data[i].CD
        i = 0
        for w in winds_py:
            self._wind_buf[i].velocity_fps = <double>w.velocity._fps
            self._wind_buf[i].direction_from_rad = <double>w.direction_from._rad
            self._wind_buf[i].until_distance_ft = <double>w.until_distance._feet
            self._wind_buf[i].max_distance_ft = <double>w.MAX_DISTANCE_FEET
            i += 1

        # Fill BCLIBCFFI_Shot: pure field mapping, no conversion logic here
        shot.bc = dm.BC
        shot.weight_grain = dm.weight._grain
        shot.diameter_inch = dm.diameter._inch
        shot.length_inch = dm.length._inch
        shot.muzzle_velocity_fps = velocity_obj._fps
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
        shot.latitude_deg = NAN if shot_info.latitude is None else <double>shot_info.latitude
        shot.azimuth_deg = NAN if shot_info.azimuth is None else <double>shot_info.azimuth
        shot.calc_step = self.get_calc_step()
        # A step of 0 or less would be replaced by the method's default in set_shot (the ABI resolves it once); the old
        # engines took the value as it was (NaN stopped the integration, 0 or less gave an empty trajectory): reject it.
        if isnan(shot.calc_step):
            raise SolverRuntimeError(
                "Non-finite integration state (NaN or Inf in position or velocity): check the shot, atmosphere and "
                "configuration inputs"
            )
        if shot.calc_step <= 0.0:
            raise ValueError("DEFAULT_TIME_STEP (times cStepMultiplier) must be positive, got %r" % shot.calc_step)
        shot.drag_table_size = n_drag
        shot.wind_count = n_winds
        shot.mach_data = self._mach_buf
        shot.cd_data = self._cd_buf
        shot.winds = self._wind_buf if n_winds > 0 else NULL

        if BCLIBCFFI_engine_set_shot(self._this, &shot, &err) != 0:
            raise_std_error(&err)
        return 0

    cdef int _reserve(CythonizedBaseIntegrationEngine self, int32_t n_drag, int32_t n_winds) except -1:
        """Makes the drag table and wind arrays at least this long. They are reused from call to call."""
        cdef void *grown
        if n_drag > self._drag_cap:
            grown = realloc(self._mach_buf, <size_t>n_drag * sizeof(double))
            if grown == NULL:
                raise MemoryError()
            self._mach_buf = <double *>grown
            grown = realloc(self._cd_buf, <size_t>n_drag * sizeof(double))
            if grown == NULL:
                raise MemoryError()
            self._cd_buf = <double *>grown
            self._drag_cap = n_drag
        if n_winds > self._wind_cap:
            grown = realloc(self._wind_buf, <size_t>n_winds * sizeof(BCLIBCFFI_Wind))
            if grown == NULL:
                raise MemoryError()
            self._wind_buf = <BCLIBCFFI_Wind *>grown
            self._wind_cap = n_winds
        return 0
