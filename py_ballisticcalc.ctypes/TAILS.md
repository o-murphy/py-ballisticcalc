# Open tails of py_ballisticcalc.ctypes

Non-blocking open items of the ctypes wrapper. All of them are for after the v3.0.0 tag; owner of each: the ctypes wrapper.

1. **Skipped spec tests on ctypes engines.** 64 spec tests in `tests/test_interpolation_spec.py` are skipped on the ctypes engines because they need `py_ballisticcalc_exts._test_helpers`; about 18 more use `cythonized_*` ids; 3 in `test_downhill_flight_bound.py` have no `RECORDED_M` for any native engine. Unblocking them needs a wrapper-neutral helper layer.
2. **Nightly "ctypes: Night Matrix (QEMU)" does not finish.** It covers ppc64le, s390x and riscv64 (`tests-ctypes.yml`) and runs the full tests, which hit the ~6 h job limit (the runs of 2026-12-19 and 2026-12-20 were `cancelled`), so there are no full results on those architectures. The PR matrix only smoke-tests cp311 manylinux and musllinux with 2 engines. The cause (slow emulation or a hang) has not been investigated.
3. **Android arm64_v8a wheel is not tested.** It is built, but its tests are skipped (no emulator); x86_64 is tested.
4. **No iOS wheel for ctypes.** The exts package has one. Decision pending with the maintainer.
5. **One unexplained crash.** GraalPy Windows x64 `ctypes+tsitouras`, nightly 2026-12-20 (run 50611144077): exit 1 without a traceback; it passed in the PR matrix. Check other nights before treating it as a flake.
6. **Release matrix is unverified end to end.** The release matrix (PR #399) publishes cp311-only `py3-none` wheels (the same files for other Pythons, PyPy and GraalPy). A real upload to TestPyPI/PyPI, and PyPI acceptance of the riscv64 manylinux/musllinux wheels, are unverified. The maintainer must first create the PyPI project `py_ballisticcalc.ctypes` and its trusted publisher.
