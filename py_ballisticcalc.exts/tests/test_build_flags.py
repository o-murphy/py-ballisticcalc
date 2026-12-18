"""setup.py selects `-msse2 -mfpmath=sse` for 32-bit x86 targets (gcc/clang) and for no other target.

setup.py runs `setup()` when imported, so the decision function is lifted out of its source instead of importing the module.
"""

import ast
from pathlib import Path

import pytest

SETUP = Path(__file__).resolve().parents[1] / "setup.py"

# setup.py is in a source checkout only: a built wheel is tested from copies of tests/ (cibuildwheel test-sources), where
# `parents[1]` is not the project folder. There is nothing to read there, and the wheel is not what this test checks.
if not SETUP.is_file():
    pytest.skip("setup.py is not next to tests/ (not a source checkout)", allow_module_level=True)


def _load():
    tree = ast.parse(SETUP.read_text())
    wanted = []
    for node in tree.body:
        if (isinstance(node, ast.FunctionDef) and node.name == "_is_x86_32bit") or (
            isinstance(node, ast.Assign) and any(getattr(t, "id", "") == "_X86_32_ARCHS" for t in node.targets)
        ):
            wanted.append(node)
    assert len(wanted) == 2
    ns: dict = {}
    exec(compile(ast.Module(body=wanted, type_ignores=[]), str(SETUP), "exec"), ns)  # noqa: S102
    return ns["_is_x86_32bit"]


is_x86_32bit = _load()


@pytest.mark.parametrize(
    ("platform_name", "machine", "bits", "expected"),
    [
        # 32-bit x86: native, cibuildwheel's linux32 container, a 32-bit userland on a 64-bit kernel, Android x86
        ("linux-i686", "i686", 32, True),
        ("linux-i386", "i386", 32, True),
        ("linux_i686", "i686", 32, True),
        ("linux-x86_64", "x86_64", 32, True),
        ("android-24-x86", "x86", 32, True),
        ("android-24-x86", "x86_64", 64, True),  # cross-build: the target is the platform string, not the host
        ("freebsd-14.0-RELEASE-i386", "i386", 32, True),
        # everything else
        ("linux-x86_64", "x86_64", 64, False),
        ("android-24-x86_64", "x86_64", 64, False),
        ("linux-aarch64", "aarch64", 64, False),
        ("linux-armv7l", "armv7l", 32, False),
        ("linux-armv7l", "x86_64", 64, False),  # cross-build host machine does not matter
        ("emscripten-4.0.9-wasm32", "wasm32", 32, False),
        ("macosx-11.0-arm64", "arm64", 64, False),
        ("macosx-10.13-x86_64", "x86_64", 64, False),
        ("win-amd64", "AMD64", 64, False),
        ("win-arm64", "ARM64", 64, False),
        ("linux-ppc64le", "ppc64le", 64, False),
        ("linux-riscv64", "riscv64", 64, False),
    ],
)
def test_is_x86_32bit(platform_name, machine, bits, expected):
    assert is_x86_32bit(platform_name, machine, bits) is expected


def test_setup_applies_the_flags_only_in_the_gcc_clang_branch():
    text = SETUP.read_text()
    gcc = text[text.index("# GCC/Clang flags") :]
    assert "_is_x86_32bit(" in gcc and '"-msse2", "-mfpmath=sse"' in gcc
    assert "-ffp-contract=off" in gcc  # still there
    before_gcc = text[: text.index("# GCC/Clang flags")]
    assert "-msse2" not in before_gcc.split("_X86_32_ARCHS", 1)[1].split("def _is_x86_32bit", 1)[0]
    assert before_gcc.count('"-msse2"') == 0
