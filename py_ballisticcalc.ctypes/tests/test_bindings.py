"""The committed ctypes bindings (_ctypesgen/_native_gen.py) are the output of regenerate_bindings.py for the header of the
bclibc submodule. Mirrors ``py_ballisticcalc.exts/tests/test_bindings.py`` (names, and what is checked)."""

import importlib.util
import re
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

HERE = Path(__file__).resolve().parent.parent
SCRIPT = HERE / "regenerate_bindings.py"
sys.path.insert(0, str(HERE))


@pytest.fixture
def regen():
    """regenerate_bindings.py (and the bclibc sources it reads) are in a source checkout, not in a built wheel: the tests
    of the generated bindings are skipped where they are not, the CI runs this folder against the wheel."""
    module = pytest.importorskip(
        "regenerate_bindings", reason="not a source checkout: the bindings are not checked here"
    )
    if not module._header().exists():
        pytest.skip("the bclibc submodule is not checked out")
    return module


def test_bindings_name_every_function_of_the_header(regen):
    header = regen.declared(regen._header().read_text())
    module = regen.functions(regen.OUT.read_text())
    assert len(header) == 45, "the v3 header declares exactly 45 functions"
    assert header <= module, f"missing from _ctypesgen/_native_gen.py: {sorted(header - module)}"


def test_bindings_bind_the_c_header_only(regen):
    text = regen.OUT.read_text()
    assert 'load_library("bclibc_ffi")' in text
    for banned in ("libcpp", "BCLIBC_FFI_V3", "BCLIBC_API", "std::"):
        assert banned not in text


def test_the_generator_is_given_the_parse_only_macro_and_not_the_old_flag(regen):
    """The header defines BCLIBC_API itself; `-D BCLIBC_API=` makes the preprocessor warn about a redefinition."""
    source = SCRIPT.read_text()
    assert '"BCLIBC_FFI_PARSE_ONLY"' in source
    assert not re.search(r'"-D",\s*"BCLIBC_API=?"', source)


def test_bindings_stamp_is_the_bclibc_of_the_checkout(regen):
    """The docstring of the generated module says which bclibc it was made from: it must be the pinned one (plan: the stamp
    test), or a bumped submodule with stale bindings passes unnoticed."""
    version = regen._bclibc.bclibc_version(regen._bclibc.shared())[0]
    assert f"of bclibc {version}." in regen.OUT.read_text().split("Do not modify", 1)[0]


def test_bindings_have_no_machine_dependent_paths(regen):
    text = regen.OUT.read_text()
    assert "/home/" not in text and "/tmp/" not in text and "/Users/" not in text


@pytest.mark.skipif(
    importlib.util.find_spec("ctypesgen") is None or shutil.which("cpp") is None, reason="needs ctypesgen and cpp"
)
def test_bindings_are_up_to_date(regen):
    done = subprocess.run(
        [sys.executable, str(SCRIPT), "--check"], capture_output=True, text=True, cwd=HERE, check=False
    )
    assert done.returncode == 0, (
        "_native_gen.py is stale: run `python regenerate_bindings.py`\n" + done.stdout + done.stderr
    )


def test_version_guard():
    import py_ballisticcalc_ctypes as pkg

    pkg.check_versions("3.1.2", "3.1.2")
    with pytest.raises(AssertionError, match="Versions must match"):
        pkg.check_versions("3.1.2", "3.1.3")
