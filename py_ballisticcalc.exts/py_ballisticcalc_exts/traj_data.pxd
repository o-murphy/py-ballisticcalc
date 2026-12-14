"""
Header file for traj_data.pyx - the dense trajectory (BCLIBCFFI_TrajSeq) and one trajectory step
"""

from libc.stdint cimport int32_t
from py_ballisticcalc_exts._bcffi cimport (
    BCLIBCFFI_BaseTrajData,
    BCLIBCFFI_TrajectoryData,
    BCLIBCFFI_TrajSeq,
)


cdef class CythonizedBaseTrajSeq:
    # Owned: created in __cinit__, destroyed in __dealloc__. integrate() appends to it through the engine.
    cdef BCLIBCFFI_TrajSeq *_this


cdef class CythonizedBaseTrajData:
    cdef BCLIBCFFI_BaseTrajData _this


cdef object TrajectoryData_from_c(const BCLIBCFFI_TrajectoryData *data)
cdef list TrajectoryData_list_from_c(const BCLIBCFFI_TrajectoryData *rows, int32_t count)
