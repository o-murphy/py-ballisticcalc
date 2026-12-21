"""The shared library built by setup.py: its SONAME (ABI v3: ``libbclibc_ffi.so.3``) and the DISABLE_SHARED_STRIP toggle.

ELF only (Linux, not wasm); the library is the one in ``py_ballisticcalc_ctypes/_native_lib`` (or the directory of
``PY_BALLISTICCALC_NATIVE_LIB_DIR``), and a test that cannot find it, or an ELF tool, is skipped.
"""

import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

SONAME = "libbclibc_ffi.so.3"

pytestmark = pytest.mark.skipif(not sys.platform.startswith("linux"), reason="ELF libraries only")


def _library() -> Path:
    override = os.environ.get("PY_BALLISTICCALC_NATIVE_LIB_DIR")
    if override:
        path = Path(override) / "libbclibc_ffi.so"
    else:
        try:
            import py_ballisticcalc_ctypes
        except ImportError:
            pytest.skip("py_ballisticcalc_ctypes is not importable")
        path = Path(py_ballisticcalc_ctypes.__file__).parent / "_native_lib" / "libbclibc_ffi.so"
    if not path.is_file():
        pytest.skip(f"{path} not found")
    if path.read_bytes()[:4] != b"\x7fELF":
        pytest.skip("not an ELF file")
    return path


def _readelf(*args: str) -> str:
    tool = shutil.which("readelf")
    if tool is None:
        pytest.skip("readelf is not available")
    return subprocess.run([tool, *args], capture_output=True, text=True, check=True).stdout


def test_soname_is_abi_v3():
    out = _readelf("-d", str(_library()))
    sonames = [line for line in out.splitlines() if "(SONAME)" in line]
    assert len(sonames) == 1, out
    assert f"[{SONAME}]" in sonames[0]


def test_strip_toggle():
    """Stripped by default (no .symtab); with DISABLE_SHARED_STRIP=1 the symbol names stay. Either way the exported
    BCLIBCFFI_* symbols are in .dynsym, so the build that produced the library tells which of the two is checked."""
    lib = _library()
    has_symtab = ".symtab" in _readelf("-S", "-W", str(lib))
    toggle = os.environ.get("DISABLE_SHARED_STRIP", "0").lower() in {"1", "true", "yes", "on"}
    assert has_symtab == toggle, (
        f"the library {'has' if has_symtab else 'has no'} .symtab but DISABLE_SHARED_STRIP is {'on' if toggle else 'off'}: "
        "run the tests with the same DISABLE_SHARED_STRIP the library was built with"
    )
