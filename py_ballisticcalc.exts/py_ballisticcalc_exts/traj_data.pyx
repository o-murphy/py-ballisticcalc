# cython: freethreading_compatible=True
"""
Low-level, high-performance trajectory buffer and interpolation helpers (Cython).

This module provides:
- CythonizedBaseTrajSeq: a contiguous C buffer of BCLIBCFFI_BaseTrajData steps (the bclibc C ABI's BCLIBCFFI_TrajSeq)
with
    append/index access.
- Monotone-preserving PCHIP (cubic Hermite) interpolation on the raw buffer without
    allocating Python objects.
- Convenience methods to locate and interpolate a point by an independent variable
    (time, mach, position.{x,y,z}, velocity.{x,y,z}) and slant_height.

Design note: the sequence is owned by the C library; every method calls the C ABI on the handle and builds the Python
result from the filled struct. A failure is a status plus a BCLIBCFFI_Error that raise_std_error() turns into the
exception.
"""

from cython cimport final
from libc.stdint cimport int32_t, INT32_MAX
from libc.stdlib cimport free, malloc
from py_ballisticcalc_exts._bcffi cimport (
    BCLIBCFFI_BaseTrajData,
    BCLIBCFFI_Error,
    BCLIBCFFI_TrajectoryData,
    BCLIBCFFI_ERR_DOMAIN,
    BCLIBCFFI_get_version,
    BCLIBCFFI_get_layout,
    BCLIBCFFI_traj_seq_create,
    BCLIBCFFI_traj_seq_destroy,
    BCLIBCFFI_traj_seq_append,
    BCLIBCFFI_traj_seq_length,
    BCLIBCFFI_traj_seq_get,
    BCLIBCFFI_traj_seq_get_at,
    BCLIBCFFI_traj_seq_get_at_slant_height,
    BCLIBCFFI_traj_seq_interpolate_at,
    BCLIBCFFI_base_traj_interpolate,
)
from py_ballisticcalc_exts.bind cimport _attribute_to_key, vector_from_xyz, check_abi_version, check_layout
from py_ballisticcalc_exts.result cimport raise_std_error, error_message
from py_ballisticcalc.trajectory_data import TrajectoryData, TrajFlag

__all__ = ('CythonizedBaseTrajSeq', 'CythonizedBaseTrajData')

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


cdef inline int32_t _index_to_c(long long idx):
    """An index as the C ABI takes it. A sequence holds fewer than 2**31 steps (an ABI count is 32 bits), so an index
    outside
    the 32-bit range is out of bounds like any other: it is clamped to the nearest 32-bit value, and the library answers
    with its out-of-bounds error (the message does not carry the index)."""
    if idx > INT32_MAX:
        return INT32_MAX
    if idx < -INT32_MAX:
        return -INT32_MAX
    return <int32_t>idx


# @final is safe with abi3: no other Cython module subclasses this type.
# If you need to subclass it from another .pyx, remove @final — see engines.pyx for context.
@final
cdef class CythonizedBaseTrajSeq:
    """Contiguous C buffer of BCLIBCFFI_BaseTrajData points with fast append and interpolation.

    Python-facing access lazily creates lightweight CythonizedBaseTrajData objects; the sequence itself is owned by the
        C library (a BCLIBCFFI_TrajSeq).
    """
    def __cinit__(self):
        cdef BCLIBCFFI_Error err
        self._this = NULL
        if BCLIBCFFI_traj_seq_create(&self._this, &err) != 0:
            self._this = NULL
            raise MemoryError(error_message(&err))

    def __dealloc__(self):
        BCLIBCFFI_traj_seq_destroy(self._this)  # NULL-safe
        self._this = NULL

    def append(self, double time, double px, double py, double pz,
               double vx, double vy, double vz, double mach):
        """Append a new point to the sequence."""
        cdef BCLIBCFFI_Error err
        cdef BCLIBCFFI_BaseTrajData data
        data.time = time
        data.px = px
        data.py = py
        data.pz = pz
        data.vx = vx
        data.vy = vy
        data.vz = vz
        data.mach = mach
        if BCLIBCFFI_traj_seq_append(self._this, &data, &err) != 0:
            raise_std_error(&err)

    def reserve(self, int min_capacity):
        """Ensure capacity is at least min_capacity (no-op if already large enough)."""
        import warnings
        warnings.warn("reserve method deprecated due to auto resources manage")
        if min_capacity < 0:
            raise ValueError("min_capacity must be non-negative")

    def __len__(self):
        """Number of points in the sequence."""
        return BCLIBCFFI_traj_seq_length(self._this)

    def __getitem__(self, idx: int) -> CythonizedBaseTrajData:
        """Return CythonizedBaseTrajData for the given index.  Supports negative indices."""
        cdef long long _i = <long long>idx
        cdef CythonizedBaseTrajData out = CythonizedBaseTrajData()
        cdef BCLIBCFFI_Error err
        if BCLIBCFFI_traj_seq_get(self._this, _index_to_c(_i), &out._this, &err) != 0:
            raise_std_error(&err)
        return out

    def interpolate_at(self, long long idx, str key_attribute, double key_value):
        """Interpolate using points (idx-1, idx, idx+1) keyed by key_attribute at key_value."""
        cdef int32_t key_kind = _attribute_to_key(key_attribute)
        cdef CythonizedBaseTrajData out = CythonizedBaseTrajData()
        cdef BCLIBCFFI_Error err
        if BCLIBCFFI_traj_seq_interpolate_at(self._this, _index_to_c(idx), key_kind, key_value, &out._this, &err) != 0:
            raise_std_error(&err)
        return out

    def get_at(self, str key_attribute, double key_value, object start_from_time=None) -> CythonizedBaseTrajData:
        """Get CythonizedBaseTrajData where key_attribute == key_value (via monotone PCHIP interpolation).

        If start_from_time > 0, search is centered from the first point where time >= start_from_time,
        and proceeds forward or backward depending on local direction, mirroring
        trajectory_data.HitResult.get_at().
        """
        cdef int32_t key_kind = _attribute_to_key(key_attribute)
        cdef CythonizedBaseTrajData out = CythonizedBaseTrajData()
        cdef double _start_from_time = 0.0
        cdef BCLIBCFFI_Error err
        if start_from_time is not None:
            _start_from_time = <double>start_from_time
        if BCLIBCFFI_traj_seq_get_at(self._this, key_kind, key_value, _start_from_time, &out._this, &err) != 0:
            raise_std_error(&err)
        return out

    def get_at_slant_height(self, double look_angle_rad, double value):
        """Get CythonizedBaseTrajData where value == slant_height === position.y*cos(a) - position.x*sin(a)."""
        cdef CythonizedBaseTrajData out = CythonizedBaseTrajData()
        cdef BCLIBCFFI_Error err
        if BCLIBCFFI_traj_seq_get_at_slant_height(self._this, look_angle_rad, value, &out._this, &err) != 0:
            raise_std_error(&err)
        return out


# @final is safe with abi3: no other Cython module subclasses this type.
# If you need to subclass it from another .pyx, remove @final — see engines.pyx for context.
@final
cdef class CythonizedBaseTrajData:
    __slots__ = ('time', 'position', 'velocity', 'mach')  # for pure python mirror consistency

    def __repr__(self):
        cls_name = self.__class__.__name__

        field_names = self.__slots__
        field_values = self.__iter__()

        content = ", ".join(
            f"{name}={repr(value)}"
            for name, value in zip(field_names, field_values)
        )
        return f"{cls_name}({content})"

    def __str__(self):
        content = ", ".join(repr(value) for value in self)
        return f"({content})"

    def __len__(self):
        return len(self.__slots__)

    def __iter__(self):
        yield self.time
        yield self.position
        yield self.velocity
        yield self.mach

    def __getitem__(self, index):
        """
        Implements access to fields by index: self[0] -> time, self[1] -> position, etc.
        Supports indexes and slices.
        """
        if index == 0:
            return self.time
        elif index == 1:
            return self.position
        elif index == 2:
            return self.velocity
        elif index == 3:
            return self.mach

        # Negative
        elif index == -4:
            return self.time
        elif index == -3:
            return self.position
        elif index == -2:
            return self.velocity
        elif index == -1:
            return self.mach

        # Slices
        elif isinstance(index, slice):
            return (self.time, self.position, self.velocity, self.mach)[index]

        raise IndexError("TrajData index out of range")

    def __eq__(self, other):
        """Implements self-comparison (self == other)."""
        if isinstance(other, CythonizedBaseTrajData):
            return (self.time == other.time and
                    self.position == other.position and
                    self.velocity == other.velocity and
                    self.mach == other.mach)

        elif len(self) == len(other):
            return all(a == b for a, b in zip(self, other))

        return NotImplemented

    @property
    def time(self):
        return self._this.time

    @property
    def mach(self):
        return self._this.mach

    # Python-facing properties return Vector, not dict
    @property
    def position(self):
        return vector_from_xyz(self._this.px, self._this.py, self._this.pz)

    @property
    def velocity(self):
        return vector_from_xyz(self._this.vx, self._this.vy, self._this.vz)

    @staticmethod
    def interpolate(str key_attribute, double key_value,
                    CythonizedBaseTrajData p0, CythonizedBaseTrajData p1, CythonizedBaseTrajData p2):
        """
        Locate the BaseTrajData point where a key reaches a value between three consecutive points.

        The point is on the cubic Hermite interpolant of the integration step (p0, p1) or (p1, p2) that
        brackets the value (velocity = derivative of the position polynomial, Mach linear); the 3-point
        PCHIP of the raw points is only the fallback when neither step brackets it.

        Args:
            key_attribute (str): Can be 'time', 'mach',
                or a vector component like 'position.x' or 'velocity.z'.
            key_value (float): The value to interpolate.
            p0, p1, p2 (CythonizedBaseTrajData):
                Any three points surrounding the point where key_attribute==value.

        Returns:
            BaseTrajData: The interpolated data point.

        Raises:
            AttributeError: If the key_attribute is not a member of BaseTrajData.
            ZeroDivisionError: If the interpolation fails due to zero division.
                               (This will result if two of the points are identical).
        """
        cdef int32_t key_kind = _attribute_to_key(key_attribute)
        cdef CythonizedBaseTrajData out = CythonizedBaseTrajData()
        cdef BCLIBCFFI_Error err
        if BCLIBCFFI_base_traj_interpolate(key_kind, key_value, &p0._this, &p1._this, &p2._this, &out._this, &err) != 0:
            if err.code == BCLIBCFFI_ERR_DOMAIN:
                raise ZeroDivisionError(error_message(&err))
            raise_std_error(&err)
        return out


cdef object TrajectoryData_from_c(const BCLIBCFFI_TrajectoryData *cpp_data):
    cdef object pydata = TrajectoryData(
        time=cpp_data.time,
        distance=TrajectoryData._new_feet(cpp_data.distance_ft),
        velocity=TrajectoryData._new_fps(cpp_data.velocity_fps),
        mach=cpp_data.mach,
        height=TrajectoryData._new_feet(cpp_data.height_ft),
        slant_height=TrajectoryData._new_feet(cpp_data.slant_height_ft),
        drop_angle=TrajectoryData._new_rad(cpp_data.drop_angle_rad),
        windage=TrajectoryData._new_feet(cpp_data.windage_ft),
        windage_angle=TrajectoryData._new_rad(cpp_data.windage_angle_rad),
        slant_distance=TrajectoryData._new_feet(cpp_data.slant_distance_ft),
        angle=TrajectoryData._new_rad(cpp_data.angle_rad),
        density_ratio=cpp_data.density_ratio,
        drag=cpp_data.drag,
        energy=TrajectoryData._new_ft_lb(cpp_data.energy_ft_lb),
        ogw=TrajectoryData._new_lb(cpp_data.ogw_lb),
        flag=TrajFlag(cpp_data.flag)
    )
    return pydata


cdef list TrajectoryData_list_from_c(const BCLIBCFFI_TrajectoryData *rows, int32_t count):
    cdef list py_list = []
    cdef int32_t i

    for i in range(count):
        py_list.append(TrajectoryData_from_c(&rows[i]))

    return py_list
