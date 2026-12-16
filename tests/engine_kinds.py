"""Which implementation an engine class comes from, by the module it is defined in (shared by the spec tests)."""

EXTS_PREFIX = "py_ballisticcalc_exts"
CTYPES_PREFIX = "py_ballisticcalc_ctypes"
TINY_PREFIX = "tiny_bclibc"


def _module(engine) -> str:
    return getattr(engine, "__module__", "") or ""


def is_exts_engine(engine) -> bool:
    """The Cython engines (py_ballisticcalc.exts)."""
    return _module(engine).startswith(EXTS_PREFIX)


def is_ctypes_engine(engine) -> bool:
    """The same bclibc engines through ctypes (py_ballisticcalc.ctypes)."""
    return _module(engine).startswith(CTYPES_PREFIX)


def is_native_engine(engine) -> bool:
    """A wrapper of the C engine of bclibc: Cython or ctypes (the tiny_bclibc driver is a different, reduced one)."""
    return is_exts_engine(engine) or is_ctypes_engine(engine)


def is_tiny_engine(engine) -> bool:
    return _module(engine).startswith(TINY_PREFIX)


_FAMILIES = ("Euler", "RK4", "VelocityVerlet", "CashKarp", "DormandPrince", "Tsitouras")


def native_namespace(engine):
    """The native engine classes of the package `engine` comes from, under the names of the Cython ones
    (``ns.CythonizedRK4IntegrationEngine`` is the ctypes ``NativeRK4IntegrationEngine`` for a ctypes engine).

    Imported lazily: only once `engine` has proven its package loadable."""
    from types import SimpleNamespace

    if is_ctypes_engine(engine):
        import py_ballisticcalc_ctypes as pkg

        prefix = "Native"
    else:
        import py_ballisticcalc_exts as pkg

        prefix = "Cythonized"
    return SimpleNamespace(
        **{f"Cythonized{f}IntegrationEngine": getattr(pkg, f"{prefix}{f}IntegrationEngine") for f in _FAMILIES}
    )


def is_native_family(engine, family: str) -> bool:
    """`engine` is the native (Cython or ctypes) engine of that family, e.g. ``"CashKarp"``."""
    return is_native_engine(engine) and engine.__name__ in (
        f"Cythonized{family}IntegrationEngine",
        f"Native{family}IntegrationEngine",
    )
