# Cython conventions for py-ballisticcalc

This document records the Cython conventions adopted by the project.
It explains naming, error handling, Global Interpreter Lock (GIL) usage, and why these choices were made.

For the platforms Cython does not serve (PyPy, GraalPy, ppc64le, s390x, riscv64) there is `py_ballisticcalc.ctypes`: the same engines through ctypes, a `py3-none` wheel with a shared library (no `abi3`; see [Installation](../install.md)).

**Goals**

- Keep hot numerical work free of the Python GIL to maximize throughput.
- Provide Python-friendly, well-tested public APIs while preserving C/C++-level performance.
- Build universal wheels using the Python stable ABI (`abi3`): one binary per platform/architecture
  works on Python 3.11 and all later standard CPython releases, without recompiling per interpreter
  version. Free-threaded Python (3.13t+) is built separately as it is incompatible with `Py_LIMITED_API`.

## GIL and `nogil`

- `nogil` helpers operate on C types only (primitives, C structs, raw pointers).
- All allocations performed in `nogil` must use C allocation (malloc/realloc) and return raw pointers; wrappers must free or wrap these pointers and raise proper Python exceptions if needed.
- Wrappers acquire GIL (are standard Python `def`) and construct Python objects from C results.

### Naming conventions

- Nogil helpers: suffix with `_nogil` or `_c_nogil` (we use `_interpolate_nogil`, `_append_nogil`).
- Try-style helpers: prefix with `_try_` for functions that return a status instead of raising (e.g. `_try_grow`).
- C/C++-level internal implementations: prefix with `_` and end with `_c` for functions that are "C/C++-level but may be called with the GIL" (e.g. `_append_c`).
- Public Python-facing methods: plain names (e.g. `append`, `interpolate_at`). These are `def` wrappers that call into `cdef`/`nogil` helpers.

### Error handling conventions

- `nogil` functions must not raise Python exceptions.
    - Use status codes (`int` or `bint`) and/or out-parameters to signal errors.
    - Example convention:
        - return 1 for success, 0 for failure; or
        - return 0 for success and negative error codes for specific failures.
- Python wrappers map status codes to Python exceptions (MemoryError, IndexError, ValueError, etc.).
- For allocators: provide `_ensure_capacity_try_nogil` that attempts realloc and returns success/failure without raising.

#### Exception annotation on nogil

- `.pxd` declarations for `nogil` functions or module-level functions should have explicit exception values. Cython warns that cimporters calling them without the GIL will require exception checks. If you intend for these functions to never raise Cython exceptions, you must declare them `noexcept`.

- Declaring them `noexcept` in the `.pxd` is the clearest way to indicate that a function will not propagate a Python exception.

- Specify an explicit exception value (e.g., `except NULL` or `except False`) where appropriate to avoid implicit exception checks if the function *can* indicate an error via its return value but does not raise a Python exception.

### .pxd and API exposure

- Declare `nogil` helpers, `cdef` functions, and `enums` in `.pxd` so they can be `cimport`ed by other Cython modules and used without Python overhead.
- Keep public Python wrappers (`def` methods) unexposed in `.pxd` by default. This encourages other Cython modules to call the `nogil` helper or `cdef` function directly instead of the Python wrapper.

#### Examples (patterns used)

- Interpolation (status return, error struct, `nogil` call):
```cython
def interpolate_at(self, Py_ssize_t idx, str key_attribute, double key_value):
    cdef int32_t key_kind = _attribute_to_key(key_attribute)   # AttributeError for an unknown key
    cdef CythonizedBaseTrajData out = CythonizedBaseTrajData()
    cdef BCLIBCFFI_Error err
    if BCLIBCFFI_traj_seq_interpolate_at(self._this, _index_to_c(idx), key_kind, key_value, &out._this, &err) != 0:
        raise_std_error(&err)            # OUT_OF_BOUNDS -> IndexError, DOMAIN/INVALID_ARGUMENT -> ValueError, ...
    return out
```

- Engine operation (config and shot first, the call without the GIL, the lock around both):
```cython
self._acquire()
try:
    self._init_trajectory(shot_info)             # set_config + set_shot, from the Python objects, every call
    with nogil:
        status = BCLIBCFFI_engine_find_apex(self._this, &apex, &err)
    if status != 0:
        raise_engine_error(&err)                 # the status table, see "The wrapper over the C ABI" below
finally:
    self._release()
```

### Practical notes

- `nogil` is only legal on functions that return C types or are annotated to not return Python objects.
- `with nogil:` blocks are used to call `nogil` helpers but the block cannot contain Python operations.
- When calling `malloc` in `nogil`, check the return value and `return NULL` on failure; do not raise Python exceptions inside `nogil`.
- In `nogil` code you can’t safely pass Python `cdef class` instances (they carry Python object headers and refcounts).

### Why this approach

- Minimizes GIL contention in tight numeric loops (integration engine and interpolation hot paths).
- Provides explicit, auditable separation of concerns (numeric work vs Python object handling).
- Gives tests and Python scripts simple interfaces while guaranteeing C/C++-level callers can use the fastest path.

## When to use `cpdef` vs `cdef` + `def` wrapper

- Use `cpdef` when:
    - The function is small and its behavior is identical whether called from Python or Cython.
    - You want a convenient, single definition that exposes both a fast C/C++-level entrypoint (for cimports) and a Python-callable function without writing a separate wrapper.
    - The function does not need special GIL management (no `nogil` core) and does not require bespoke exception mapping or complex Python-object construction.

- Prefer `cdef` + `def` wrapper when:
    - The hot-path work must run without the GIL (you need a `nogil` numeric core) or you need tight control over GIL acquire/release.
    - The function must return Python objects, raise Python exceptions, or perform Python-side housekeeping that should only live in the wrapper.
    - You need different behavior or different APIs for C callers vs Python callers (for example, C callers get raw pointers or status codes while Python callers get high-level objects and exceptions).
    - You want to avoid exposing a C/C++-level symbol to other modules inadvertently; `cdef` keeps the C API internal unless you explicitly declare it in a `.pxd`.

- Rationale

    `cpdef` is convenient and can be slightly faster for Python callers than a handwritten wrapper, but it bundles the Python-callable surface with the C implementation. That reduces flexibility and clarity: you get less explicit control of error translation, GIL handling, and resource lifetimes. For numeric hot paths and any code that must be `nogil`-safe, the `cdef` + `def` wrapper pattern is safer and clearer: the `cdef` core can be `nogil` and return C-only results/statuses while the `def` wrapper handles Python conversions and raises exceptions. This separation also helps prevent `cimport` cycles that can occur when `cpdef` methods from different modules call each other.

- Practical decision rule

    - If the function is purely a utility that both Cython modules and Python code will call and it neither needs `nogil` nor special exception mapping, `cpdef` is acceptable.
    - If the function is a hot numeric path, manipulates raw buffers/pointers, or needs careful error/status handling, implement a `cdef` nogil core and a `def` wrapper.

## The wrapper over the C ABI

The extension binds only the public C header of bclibc, `bclibc/ffi/bclibc_ffi.h` (the C ABI, v3): no C++ headers, no `std::`
types in the `.pxd` files. `_bcffi.pxd` is generated from the header by `py_ballisticcalc.exts/regenerate_bindings.py`
(autopxd2; `tests/test_bindings.py` fails when the committed file is out of date). The engine and the trajectory sequence are
opaque handles (`BCLIBCFFI_Engine *`, `BCLIBCFFI_TrajSeq *`), created in `__cinit__` and destroyed in `__dealloc__`. The
modules that call the ABI compile the ABI unit and the core into themselves, so each `.so` stays self-contained.

Rules the wrapper follows (the contract is `docs/abi_v3/plan.md` of bclibc):

1. **Per-call `set_config` + `set_shot`.** Every operation first uploads the engine config and the shot from the Python
   objects (`_init_trajectory`), so a change made on an existing instance is seen and nothing is cached between calls. The
   arrays of the drag table and of the winds live in buffers owned by the engine object and are reused from call to call.
   A `DEFAULT_TIME_STEP` of 0 or less is rejected here: `set_shot` would otherwise replace it by the method's default.
2. **Search operations overwrite the aim of the engine** (the barrel elevation of the descriptor); the next call sets the shot
   again, so this is invisible to the caller.
3. **Borrowed rows are copied out.** `engine_integrate` returns records that stay valid only until the next integrate on the
   engine (or its destruction); the wrapper `memcpy`s them inside the `nogil` block, right after the call, and builds the
   Python objects from its own copy. A `CythonizedBaseTrajSeq` row is valid until the next integrate or destroy as well.
4. **One operation at a time per engine: a lock.** The ABI engine is single-threaded (one engine per thread) and the wrapper's
   scratch buffers are shared by the calls of one object, so every operation (config and shot upload, the C call, the copy-out
   of the rows and the step statistics of the adaptive engines) runs under a per-engine OS lock (`PyThread_type_lock`). It is
   not a critical section: it stays held while the GIL is released. A thread that has to wait releases the GIL first, so the
   holder can always finish. The lock is not reentrant: an operation never calls another operation of the same engine.
5. **Status mapping.** A function returns a status and fills a `BCLIBCFFI_Error`; no exception crosses the ABI. For the
   `engine_*` functions the wrapper strips the `Value error (` / `Runtime error (` decoration of the core message (the last `)`
   strictly after the prefix); for the others the text is taken as is. 1 `SolverRuntimeError`; 2 `OutOfRangeError`;
   3 `ZeroFindingError`; 4 `InterceptionError` (carrying `raw_data` and `full_data`); 6 and 7 `ValueError`; 8 `IndexError`;
   9, 10, 5 and an unknown status `RuntimeError`. The static `BaseTrajData.interpolate` maps DOMAIN to `ZeroDivisionError`.
   A zero-point result with `has_point == 0` raises `SolverRuntimeError`; a successful integrate whose termination reason is
   not one of the four reasons raises `RuntimeError`.
6. **Indices** are 32-bit in the ABI and 64-bit in Python: the wrapper clamps them, so a huge index gives `IndexError`.
7. **Version check at import** (`check_abi_version`): a non-numeric library version is accepted, an equal major is accepted,
   anything else is an `ImportError`.

### Build flags

- `-ffp-contract=off` (GCC and Clang, also set on iOS): the exts must not fuse multiply-adds, or the last bit of a result would differ
  from the recorded values of the reference platform. MSVC and ARM64 are not verified (bclibc `docs/abi_v3/phase7_gaps.md`, G9).
- On 32-bit x86 (Linux i686, Android x86) gcc and clang default to the x87 FPU, whose 80-bit intermediates do not give the bits of
  SSE2 (x86-64 and the other targets). `setup.py` therefore adds `-msse2 -mfpmath=sse` there, and only there: the target is read from
  `sysconfig.get_platform()` (cibuildwheel's `_PYTHON_HOST_PLATFORM`, e.g. `linux-i686`), and from the pointer size and machine for a 32-bit
  userland on a 64-bit kernel (`_is_x86_32bit`, covered by `tests/test_build_flags.py`). x86-64, ARM, wasm32 and MSVC are untouched;
  MSVC x86 compiles for SSE2 by default (`/arch:SSE2`, since Visual Studio 2012). bclibc's own CMake build does the same (bclibc G11).
- `CYTHON_SAFETY=1`, `CYTHON_COVERAGE=1`, `CYTHON_FORCE_REGEN=1` and `DISABLE_SHARED_STRIP=1` are read by `setup.py`.
- The bclibc submodule is pinned by commit; `py_ballisticcalc_exts/external/bclibc` must be initialised before a build
  (`git submodule update --init --recursive`). The version of the library is checked at import (rule 7).

The tests that need the core directly (the per-Mach drag value, the atmosphere density) live in the bclibc C++ tests; the Python
side checks the same quantities through the records of a trajectory (`tests/test_python_parity.py`).

## Memory / leak detection strategy

We intentionally avoid embedding ad‑hoc global allocation counters inside the C core. Instead we rely
on layered techniques that scale better and keep production code minimal:

1. Deterministic construction/destruction loops (stress tests)
     - Repeatedly build and discard objects (e.g. drag curves, Mach lists, trajectory buffers) inside
         a pytest `@pytest.mark.stress` test. If RSS or object counts trend upward unbounded, investigate.
     - Keep the loop count high enough to amplify tiny leaks (hundreds–thousands) but bounded to keep CI fast.

2. Python heap/object monitoring (snapshots and trend checks)
     - Use `tracemalloc` inside a `@pytest.mark.stress` test to obtain a before/after snapshot across a high‑iteration drag evaluation or trajectory generation loop. Rather than asserting on raw absolute bytes (which can be noisy across allocators/platforms), we:
         1. Warm up (one integration) to populate caches/one‑time allocations.
         2. Start tracing, run N evaluation batches, force a `gc.collect()` between batches.
         3. Compare snapshots; fail only if net retained size exceeds a conservative threshold (kept local to the test as a constant so CI adjustments are simple).
     - Example idiom (trimmed):

        ```python
        import tracemalloc, gc
        tracemalloc.start()
        snap0 = tracemalloc.take_snapshot()
        for _ in range(BATCHES):
            run_drag_evals()
            gc.collect()
        snap1 = tracemalloc.take_snapshot()
        total_diff = sum(stat.size_diff for stat in snap1.compare_to(snap0, 'filename'))
        assert total_diff < LEAK_THRESHOLD_BYTES
        ```
     - We deliberately scope thresholds and batch counts inside the test (no env vars) to keep behavior deterministic and self‑documenting.

3. Platform tools (C allocations / native leaks)
     - Linux / WSL: `valgrind --leak-check=full python -m pytest tests -k stress` (slow but definitive)
     - AddressSanitizer (ASan): build extension with `CFLAGS="-O2 -g -fsanitize=address"` &
         `LDFLAGS="-fsanitize=address"` then run stress tests; reports use‑after‑free, double free, leaks.
         The optional workflow `.github/workflows/exts-asan.yml` (nightly and manual) does this with ASan and UBSan:
         the runtimes are `LD_PRELOAD`ed into the uninstrumented interpreter and `detect_leaks=0`.
     - macOS: `leaks` tool or Instruments (Allocations & Leaks templates).
     - Windows: Visual Studio Diagnostics, Dr. Memory, or Application Verifier + Debug CRT (set
         `_CrtSetDbgFlag(_CRTDBG_ALLOC_MEM_DF | _CRTDBG_LEAK_CHECK_DF)` inside a small harness).

4. Cython boundary audits
     - Enable Cython annotation (`CYTHON_ANNOTATE=1`) to inspect Python interaction hot spots.
     - Review that every `malloc` / `realloc` / `calloc` has a matching `free` in normal and error paths.
     - Ensure early returns after partial allocation free prior blocks.

5. Monitoring RSS (coarse indicator)
     - Use `psutil.Process().memory_info().rss` sampled before/after a stress loop. Accept small (<1–2%) drift
         due to allocator fragmentation but investigate linear growth.

### When to escalate
Use lightweight Python tooling first (stress + tracemalloc). Escalate to Valgrind / ASan only when a leak
pattern is confirmed or a corruption (crash, inconsistent data) is suspected.

## Debugging tips
- Reproduce failure with a focused pytest call (pass the test path) to avoid long runs.
- Add temporary debug prints in Python-side filter rather than in C to avoid recompiles.
- To iterate on Cython code rapidly: keep `pyx` edits small and incremental, run `py -m pip install -e ./py_ballisticcalc.exts` to rebuild the extension in-place.

### Troubleshooting native issues
- Crash inside C function: rebuild with `-O0 -g` and run under `gdb --args python -m pytest ...`.
- Sporadic NaNs in trajectory: print intermediate Mach, density, drag values for the iteration where the
    NaN first appears; confirm inputs within expected ranges; check for division by zero in slope formulas.

## Contribution checklist
- Keep parity: match Python reference implementations for event semantics unless you intentionally change behavior (document that change).
- Add tests for any public behavioral change.
- Keep Cython numeric code focused on inner loops and return dense samples for Python post-processing.

### Tests
* `pytest ./py_ballisticcalc.exts/tests` for cython-specific tests.
* We use `@pytest.mark.stress` to keep stress tests separate.  To run those: `pytest ./py_ballisticcalc.exts/tests -m stress`

## `@final` and the abi3 (stable ABI) constraint

The wheels for this package are built against the Python stable ABI (`Py_LIMITED_API=0x030B0000`,
producing `cp311-abi3-*` wheels). This interacts with Cython's `@final` decorator on `cdef class`
types in a non-obvious way.

### How it breaks

Without `Py_LIMITED_API`, Cython initialises extension types directly through `PyTypeObject` /
`PyType_Ready()`. With `Py_LIMITED_API`, Cython is forced to use `PyType_FromSpec()`. When a type
is marked `@final`, Cython omits `Py_TPFLAGS_BASETYPE` from the type spec. `PyType_FromSpec()`
enforces this flag strictly: any attempt to create a subtype — even from another Cython module at
import time — raises `TypeError: type '...' is not an acceptable base type`.

### Rule of thumb

| Situation | Use `@final`? |
|---|---|
| `cdef class` — nothing in any `.pyx` subclasses it | ✅ safe |
| `cdef class` — subclassed by another Cython module | ❌ omit `@final`; add a comment explaining why |
| `cdef` function | ✅ safe — unrelated to `Py_TPFLAGS_BASETYPE` |

### Current exceptions

`CythonizedRK4IntegrationEngine`, `CythonizedEulerIntegrationEngine` and
`CythonizedVelocityVerletIntegrationEngine` (all in `engines.pyx`) intentionally omit `@final`:
the three are kept open so that they may be subclassed (the test harness that subclassed the RK4 engine is gone: the exts now wrap the
bclibc C ABI and the tests use the public engine API).
All other `cdef class` types in this package keep `@final` and are safe.

### Free-threaded Python (`Py_GIL_DISABLED`)

`Py_LIMITED_API` and `Py_GIL_DISABLED` (Python 3.13t / 3.14t) are mutually incompatible —
CPython [issue #111506](https://github.com/python/cpython/issues/111506). The build system
detects `Py_GIL_DISABLED` at build time (`setup.py`) and automatically disables `Py_LIMITED_API`
for free-threaded builds. Those wheels are tagged `cp313t-cp313t-*` / `cp314t-cp314t-*` rather
than `cp311-abi3-*`.

Python 3.15 adds the Stable ABI for free-threaded builds (`abi3t`, PEP 803), which would let one wheel serve both
regular and free-threaded interpreters. It is **not** used here: it needs the `PyModExport_*` module entry point
and opaque object layouts, which Cython has not released yet (see
[cython/cython#7399](https://github.com/cython/cython/issues/7399)), and attribute access to `cdef class`
members inside `nogil` blocks is a known limitation of it with module state
([#7905](https://github.com/cython/cython/issues/7905)). So 3.15 is covered by `cp311-abi3` plus a separate `cp315t` wheel.
