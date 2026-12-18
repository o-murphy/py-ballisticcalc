"""The checks the wrapper makes of a bclibc_ffi library before it uses it: the version rule and the layout rule of
bclibc_ffi.h ("Versioning and growth", ``BCLIBCFFI_get_layout``).

Pure Python: no library is loaded and nothing of py_ballisticcalc is imported, so the rules can be tested on their own.
Both fail with ImportError (the library is refused at load time). Same rules as ``py_ballisticcalc_exts/bind.pyx``.
"""

import ctypes
import re
from collections.abc import Sequence

# the structs of BCLIBCFFI_get_layout, in the order of the table, without the BCLIBCFFI_ prefix
LAYOUT_STRUCTS = (
    "BaseTrajData",
    "TrajectoryData",
    "Error",
    "Config",
    "Wind",
    "Shot",
    "MaxRangeResult",
    "ZeroPointResult",
    "ZeroInit",
    "StepStats",
)

_VERSION_PREFIX = re.compile(r"(\d+)\.(\d+)\.(\d+)")
# what `git describe` appends to the last tag when the checkout is past it: "-<commits since the tag>-g<hash>"
_DESCRIBE_TAIL = re.compile(r"-\d+-g[0-9a-f]+")
# what _bclibc.write_version_header writes into version.h of a source build that has no tag to describe (a shallow clone, a
# copy without .git): 0.1.0-git-<hash> or 0.1.0-dev. FOLLOW-UP: the build should emit the real git-describe version, and this
# exception goes away.
_UNTAGGED_BUILD = re.compile(r"0\.1\.0-(?:git-[0-9a-zA-Z]+|dev)$")


def check_abi_version(version: str | bytes, major: int, minor: int) -> None:
    """Raises ImportError when the library is not usable by a wrapper written for the C ABI ``major.minor``.

    The library's version is the numeric MAJOR.MINOR.PATCH prefix of ``BCLIBCFFI_get_version()``; the library is compatible
    when its MAJOR equals ``major`` and its MINOR is at least ``minor`` (a newer minor only adds); PATCH is ignored. Skipped
    (no error): a string without a numeric prefix, a build before the v3.0.0 tag, which reports the ``git describe`` of its
    checkout ("2.2.1-124-g1a5b6a1": the previous major plus a describe tail, docs/abi_v3/phase7_gaps.md G2), and the two forms
    of a source build that has no tag at all (``0.1.0-git-<hash>``, ``0.1.0-dev``).
    """
    if isinstance(version, bytes):
        version = version.decode("ascii", "replace")
    found = _VERSION_PREFIX.match(version)
    if found is None:
        return
    library_major, library_minor = int(found.group(1)), int(found.group(2))
    if library_major == major:
        if library_minor < minor:
            raise ImportError(f"bclibc {version} is older than the C ABI {major}.{minor} this wrapper was written for")
        return
    if library_major < major and (
        _DESCRIBE_TAIL.match(version, found.end()) is not None or _UNTAGGED_BUILD.match(version) is not None
    ):
        return  # a development build before the v3.0.0 tag
    raise ImportError(f"bclibc {version} is not of the C ABI {major} this wrapper was written for ({major}.{minor})")


def layout_values(structs: Sequence[type[ctypes.Structure]]) -> list[int]:
    """What ``BCLIBCFFI_get_layout`` lists: for each struct its sizeof, then the offset of every member in declaration order."""
    values: list[int] = []
    for struct in structs:
        values.append(ctypes.sizeof(struct))
        values.extend(getattr(struct, field[0]).offset for field in struct._fields_)
    return values


def check_layout(values: Sequence[int], structs: Sequence[type[ctypes.Structure]], field_count: int) -> None:
    """Raises ImportError unless the first ``field_count`` values of the library's layout table equal those of ``structs``.

    Values beyond ``field_count`` (structs a later minor version appends) are not compared. A library that returns fewer
    values than ``field_count`` is older than the wrapper.
    """
    if len(values) < field_count:
        raise ImportError(
            f"the bclibc_ffi library is older than this wrapper: its layout table has {len(values)} values, {field_count} expected"
        )
    ours = layout_values(structs)
    for index in range(field_count):
        if index < len(ours) and values[index] == ours[index]:
            continue
        position = 0
        for struct in structs:
            size = 1 + len(struct._fields_)
            if index < position + size:
                what = "sizeof" if index == position else f"offset of {struct._fields_[index - position - 1][0]}"
                raise ImportError(
                    f"the layout of {struct.__name__} differs from the library's ({what}: library {values[index]}, "
                    f"ctypes {ours[index]}): the bindings do not match the library"
                )
            position += size
        raise ImportError(f"the layout table of the library does not match the wrapper's structures (value {index})")
