"""The committed _bcffi.pxd is the output of regenerate_bindings.py for the header of the bclibc submodule."""

from __future__ import annotations

import re
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "regenerate_bindings.py"
HEADER = ROOT / "py_ballisticcalc_exts/external/bclibc/include/bclibc/ffi/bclibc_ffi.h"
PXD = ROOT / "py_ballisticcalc_exts/_bcffi.pxd"

pytestmark = pytest.mark.skipif(not HEADER.exists(), reason="source tree only (the bclibc submodule is not checked out)")


def test_pxd_names_every_function_of_the_header():
    header = set(re.findall(r"\bBCLIBCFFI_[a-z0-9_]+(?=\s*\()", HEADER.read_text()))
    pxd = set(re.findall(r"\bBCLIBCFFI_[a-z0-9_]+", PXD.read_text()))
    assert header, "no function found in the header"
    assert header <= pxd, f"missing in _bcffi.pxd: {sorted(header - pxd)}"


def test_pxd_binds_the_c_header_only():
    text = PXD.read_text()
    assert 'cdef extern from "bclibc/ffi/bclibc_ffi.h"' in text
    for banned in ("libcpp", "std_functional", "BCLIBC_", "namespace"):
        assert banned not in text.replace("BCLIBCFFI_", "")


def test_pxd_is_up_to_date():
    pytest.importorskip("autopxd", reason="autopxd2 is a development dependency")
    r = subprocess.run([sys.executable, str(SCRIPT), "--check"], capture_output=True, text=True, cwd=ROOT)
    assert r.returncode == 0, r.stdout + r.stderr
