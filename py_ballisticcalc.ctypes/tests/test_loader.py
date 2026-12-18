"""The load-time rules of the wrapper, in ``py_ballisticcalc_ctypes._loader``: they need neither the library nor bclibc.

* the version rule of the header ("Versioning and growth"): the library is compatible when MAJOR is equal and the library's
  MINOR >= the wrapper's MINOR, PATCH is ignored; a string without a numeric prefix is skipped; a build before the v3.0.0 tag
  returns the ``git describe`` of its checkout ("2.2.1-124-g1a5b6a1": the previous major plus a describe tail), which is skipped
  too (docs/abi_v3/phase7_gaps.md, G2). Same table as ``py_ballisticcalc.exts/tests/test_abi_wrapper.py``.
* the layout rule: the first ``BCLIBCFFI_LAYOUT_FIELD_COUNT`` values of ``BCLIBCFFI_get_layout`` (the sizeof of every struct
  and the offsetof of its members, in declaration order) equal what ctypes reports for the wrapper's structures.
"""

import ctypes

import pytest
from _lazy import lazy

_loader = lazy("py_ballisticcalc_ctypes._loader")

# ---- version rule ---------------------------------------------------------------------------------------------------

ACCEPTED = [
    # (library version, wrapper (major, minor))
    ("3.0.0", (3, 0)),
    ("3.0.7", (3, 0)),  # PATCH is ignored
    ("3.9.0", (3, 0)),  # a newer minor only adds
    ("3.1.0", (3, 1)),
    ("3.2.5", (3, 1)),
    ("3.0.0-rc1", (3, 0)),  # a suffix after the numbers
    ("3.0.0-5-gabc1234", (3, 0)),  # a describe tail on the ABI version itself
    ("2.2.1-124-g1a5b6a1", (3, 0)),  # a pre-tag development build: the previous major plus a describe tail (G2)
    ("1.0.0-3-gabc", (3, 0)),
    # what _bclibc.bclibc_version writes into version.h of a build that has no tag to describe (a shallow clone): 0.1.0-git-<hash>
    # or 0.1.0-dev. The library built by this package's setup.py reports it, so it must load (the exts rule alone refuses it)
    ("0.1.0-git-1a5b6a1", (3, 0)),
    ("0.1.0-dev", (3, 0)),
    ("", (3, 0)),  # no numeric prefix: nothing to conclude from it
    ("dev", (3, 0)),
    ("unknown", (3, 0)),
    ("v3.0.0", (3, 0)),  # a leading "v" is not a numeric prefix
    ("1a5b6a1", (3, 0)),
    ("3.0", (3, 0)),  # two numbers are not MAJOR.MINOR.PATCH
]
REJECTED = [
    ("4.0.0", (3, 0)),  # another major
    ("2.2.1", (3, 0)),  # the previous major, tagged: a real v2 library
    ("2.9.9", (3, 0)),
    ("9.0.0-1-gabc", (3, 0)),  # a LARGER major with a describe tail is not a pre-tag build
    ("3.0.9", (3, 1)),  # the library's minor is lower than the wrapper's
    ("3.1.0", (3, 2)),
    ("2.2.1-g1a5b6a1", (3, 0)),  # no commit count: not the shape `git describe` gives
]


@pytest.mark.parametrize("version, wrapper", ACCEPTED)
def test_version_rule_accepts(version, wrapper):
    _loader.check_abi_version(version, *wrapper)


@pytest.mark.parametrize("version, wrapper", ACCEPTED)
def test_version_rule_accepts_bytes_as_get_version_returns_it(version, wrapper):
    _loader.check_abi_version(version.encode("ascii"), *wrapper)  # BCLIBCFFI_get_version() is a c_char_p


@pytest.mark.parametrize("version, wrapper", REJECTED)
def test_version_rule_rejects(version, wrapper):
    with pytest.raises(ImportError) as info:
        _loader.check_abi_version(version, *wrapper)
    assert version in str(info.value)  # the message says which library was refused


def test_version_rule_message_names_both_versions():
    with pytest.raises(ImportError, match=r"3\.0.*4\.0\.0|4\.0\.0.*3\.0"):
        _loader.check_abi_version("4.0.0", 3, 0)


def test_non_ascii_version_is_not_a_crash():
    _loader.check_abi_version(b"\xff\xfe", 3, 0)  # decoded with replacement; no numeric prefix, so skipped


# ---- layout rule ----------------------------------------------------------------------------------------------------


class _Ref(ctypes.Structure):
    _fields_ = [("a", ctypes.c_int32), ("b", ctypes.c_int16), ("c", ctypes.c_int8), ("d", ctypes.c_int8)]


class _RefNested(ctypes.Structure):
    _fields_ = [("head", ctypes.c_int32), ("inner", _Ref), ("text", ctypes.c_char * 12), ("tail", ctypes.c_double)]


def test_layout_values_are_sizeof_then_the_offsets_in_declaration_order():
    # _Ref: size 8, offsets 0, 4, 6, 7
    assert _loader.layout_values([_Ref]) == [8, 0, 4, 6, 7]
    # the nested struct is one member (its offset only), a char array too
    assert _loader.layout_values([_RefNested]) == [
        ctypes.sizeof(_RefNested),
        0,
        _RefNested.inner.offset,
        _RefNested.text.offset,
        _RefNested.tail.offset,
    ]
    assert _loader.layout_values([_Ref, _RefNested])[:5] == [8, 0, 4, 6, 7]  # structs follow each other


def test_layout_names_the_ten_structs_of_the_header_in_order():
    assert _loader.LAYOUT_STRUCTS == (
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


def test_layout_accepts_a_matching_table():
    table = _loader.layout_values([_Ref, _RefNested])
    _loader.check_layout(table, [_Ref, _RefNested], len(table))


def test_layout_ignores_the_values_a_newer_library_appends():
    table = _loader.layout_values([_Ref])
    _loader.check_layout([*table, 99, 98, 97], [_Ref], len(table))  # a struct added by a later minor version


def test_layout_names_are_not_compared_only_the_layout():
    class Renamed(ctypes.Structure):
        _fields_ = [("w", ctypes.c_int32), ("x", ctypes.c_int16), ("y", ctypes.c_int8), ("z", ctypes.c_int8)]

    _loader.check_layout(_loader.layout_values([_Ref]), [Renamed], 5)


def test_layout_rejects_a_library_with_fewer_values_than_the_wrapper_counts():
    table = _loader.layout_values([_Ref])
    with pytest.raises(ImportError, match="older"):
        _loader.check_layout(table[:-1], [_Ref], len(table))


def _wrong_offsets():
    class Wrong(ctypes.Structure):  # the same size (8) and count as _Ref, the offsets of the last two differ
        _fields_ = [("a", ctypes.c_int32), ("b", ctypes.c_int8), ("c", ctypes.c_int8), ("d", ctypes.c_int16)]

    return Wrong


def _wrong_size():
    class Wrong(ctypes.Structure):
        _fields_ = [
            ("a", ctypes.c_int32),
            ("b", ctypes.c_int16),
            ("c", ctypes.c_int8),
            ("d", ctypes.c_int8),
            ("e", ctypes.c_int32),
        ]

    return Wrong


def _wrong_count():
    class Wrong(ctypes.Structure):
        _fields_ = [("a", ctypes.c_int32), ("b", ctypes.c_int16), ("c", ctypes.c_int16)]

    return Wrong


@pytest.mark.parametrize("make_wrong", [_wrong_offsets, _wrong_size, _wrong_count])
def test_layout_rejects_a_structure_that_differs(make_wrong):
    wrong = make_wrong()
    table = _loader.layout_values([_Ref])
    with pytest.raises(ImportError, match="layout"):
        _loader.check_layout(table, [wrong], len(table))


def test_layout_error_names_the_struct_and_the_member():
    wrong = _wrong_offsets()
    wrong.__name__ = "BCLIBCFFI_Probe"
    table = _loader.layout_values([_Ref])
    with pytest.raises(ImportError) as info:
        _loader.check_layout(table, [wrong], len(table))
    assert "BCLIBCFFI_Probe" in str(info.value)


def test_layout_difference_in_the_last_compared_value_is_found():
    table = _loader.layout_values([_Ref])
    table[-1] += 1
    with pytest.raises(ImportError):
        _loader.check_layout(table, [_Ref], len(table))


def test_layout_difference_beyond_the_count_is_not_compared():
    table = _loader.layout_values([_Ref, _RefNested])
    table[-1] += 1  # inside _RefNested, past the first 5 values
    _loader.check_layout(table, [_Ref], 5)
