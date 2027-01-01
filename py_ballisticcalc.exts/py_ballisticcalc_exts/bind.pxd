# pxd for py_ballisticcalc_exts.bind: the small helpers that every module of the extension shares (units, the
# interpolation
# keys, the version check of the C ABI). Nothing here calls the C ABI.
from libc.stdint cimport int32_t


# Helper functions to create unit objects
cdef object feet_from_c(double val)
cdef object rad_from_c(double val)
cdef object vector_from_xyz(double x, double y, double z)

# the BCLIBCFFI_BaseTrajInterpKey value of a Python attribute name ('time', 'mach', 'position.x', ...)
cdef int32_t _attribute_to_key(str key_attribute) except -1

# Compares the library version (BCLIBCFFI_get_version()) with the ABI version of the header this module was built with.
cdef int check_abi_version(const char *library_version) except -1

# Raises ImportError unless the layout table of the library (its BCLIBCFFI_get_layout, passed by the calling module: each module
# that compiles the core in has its own copy) equals sizeof/offsetof of the structs of this extension.
cdef int check_layout(int32_t (*get_layout)(int32_t *, int32_t) noexcept nogil) except -1
