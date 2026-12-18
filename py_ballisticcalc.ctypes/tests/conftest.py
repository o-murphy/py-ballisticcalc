"""Fixtures of the ctypes wrapper tests: the loaded library and a spy over the native functions.

The wrapper calls every native function through ``py_ballisticcalc_ctypes._native._G.<name>``, looked up when the call is
made (not bound at import), so a test can put a recording function in its place with ``monkeypatch.setattr``. That is the
one seam these tests use; no test reads the wrapper's other private state except the names the wrapper's contract defines
(see the commit message of the tests).
"""

import ctypes
import gc
import os
import threading

import pytest
from _lazy import lazy

native = lazy("py_ballisticcalc_ctypes._native")


@pytest.fixture(scope="session")
def G():
    """The generated bindings with the library loaded; the tests skip where the bclibc_ffi library is not built here.

    Only "the library file is not there" skips: a library that is there and refused (version, layout) fails the tests.
    In CI (``CI`` or ``CIBUILDWHEEL`` set: the wheel under test carries the library) a missing library fails too, so
    that these tests can never be skipped there.
    """
    in_ci = bool(os.environ.get("CI") or os.environ.get("CIBUILDWHEEL"))

    def missing(why):
        (pytest.fail if in_ci else pytest.skip)(f"the bclibc_ffi library is not built here: {why}")

    try:
        native._load_library()
    except ImportError as exc:
        if str(exc).startswith("Could not load"):
            missing(exc)
        raise
    except OSError as exc:
        missing(exc)
    return native._G


def handle_of(pointer) -> int | None:
    """The address a ctypes pointer to an engine holds (None for NULL / not a pointer)."""
    try:
        return ctypes.cast(pointer, ctypes.c_void_p).value
    except ctypes.ArgumentError:
        return None


class Spy:
    """Records, and optionally slows or gates, the native functions of ``_G`` that a test names.

    ``calls[name]`` counts the calls. For the engine functions ``active``/``max_active`` count the calls that are inside
    the native function at the same moment: per engine handle (``max_per_handle``) and in all (``max_total``).
    """

    def __init__(self, G, monkeypatch):
        self.G = G
        self.monkeypatch = monkeypatch
        self.calls: dict[str, int] = {}
        self.created = 0
        self._dead: set[int | None] = set()  # addresses of destroyed engines not yet reused by a create
        self._live: set[int | None] = set()  # addresses of engines created while counting and not destroyed yet
        self.destroyed: list[int] = []
        self._mutex = threading.Lock()
        self._active_per_handle: dict[int, int] = {}
        self._active_total = 0
        self.max_per_handle = 0
        self.max_total = 0

    def wrap(self, name, *, before=None, delay=0.0):
        """Replace G.<name> by a function that records, calls ``before(handle)`` and sleeps ``delay`` s inside the call."""
        import time

        original = getattr(self.G, name)

        def spy(*args):
            handle = handle_of(args[0]) if args else None
            with self._mutex:
                self.calls[name] = self.calls.get(name, 0) + 1
                if handle is not None:
                    n = self._active_per_handle.get(handle, 0) + 1
                    self._active_per_handle[handle] = n
                    self.max_per_handle = max(self.max_per_handle, n)
                self._active_total += 1
                self.max_total = max(self.max_total, self._active_total)
            try:
                if before is not None:
                    before(handle)
                if delay:
                    time.sleep(delay)
                return original(*args)
            finally:
                with self._mutex:
                    self._active_total -= 1
                    if handle is not None:
                        self._active_per_handle[handle] -= 1

        self.monkeypatch.setattr(self.G, name, spy)
        return original

    def count_lifecycle(self):
        """Count the engines created and record the handle of every engine destroyed (the real functions still run)."""
        gc.collect()  # engines that earlier tests left behind are finalised now, not in the middle of this test
        create = self.G.BCLIBCFFI_engine_create
        destroy = self.G.BCLIBCFFI_engine_destroy

        def spy_create(out, err):
            status = create(out, err)
            if status == 0:
                self.created += 1
                address = handle_of(getattr(out, "_obj", None))
                self._dead.discard(address)  # malloc reuses the address of a destroyed engine
                self._live.add(address)
            return status

        def spy_destroy(handle):
            address = handle_of(handle)
            if address not in self._live and address not in self._dead:
                # an engine of an earlier test, finalised late (GraalPy collects lazily): not part of this test's count
                return destroy(handle)
            again = address in self._dead
            self._live.discard(address)
            self._dead.add(address)
            self.destroyed.append(address)
            if again:
                return None  # a second destroy of one handle is what the tests report; the library would abort on it
            return destroy(handle)

        self.monkeypatch.setattr(self.G, "BCLIBCFFI_engine_create", spy_create)
        self.monkeypatch.setattr(self.G, "BCLIBCFFI_engine_destroy", spy_destroy)


@pytest.fixture
def spy(G, monkeypatch):
    return Spy(G, monkeypatch)
